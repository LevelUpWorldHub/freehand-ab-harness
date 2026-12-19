# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import copy
import shutil
import tempfile
import unittest
from unittest import mock

from freehand import sim
from freehand.memory import ScopedMemoryStore
from freehand.tasks import suite

BIG = {"max_usd": 100.0, "max_steps": 200, "max_tokens": 10 ** 7, "max_wall_s": 10 ** 5}
PERFECT = {"slip": 0.0, "bait": 0.0, "adapt": 1.0, "verify": 1.0, "poll_ok": 1.0, "timeout_ok": 1.0, "note_skill": 1.0,
           "prune_skill": 1.0, "summary_loss": 0.0}
TASKS = {t["id"]: t for t in suite()}


def perfect_behavior():
    b = copy.deepcopy(sim.BEHAVIOR)
    for prof in b.values():
        for arm in prof.values():
            for k, v in PERFECT.items():
                if k in arm:
                    arm[k] = v
    return b


class SimTests(unittest.TestCase):
    def test_oracle_agent_passes_every_task_on_both_arms(self):
        with mock.patch.object(sim, "BEHAVIOR", perfect_behavior()):
            for profile in sim.PROFILES:
                for arm in sim.ARMS:
                    for tid, t in TASKS.items():
                        with self.subTest(profile=profile, arm=arm, task=tid):
                            r = sim.run_task(t, profile, arm, 0, 1, budget_override=BIG)
                            self.assertTrue(r["passed"], r)
                            self.assertIsNone(r["abort"])

    def test_deterministic(self):
        t = TASKS["T06-long-horizon-chain"]
        a = sim.run_task(t, "weaker", "freehand_minimal", 3, 5)
        b = sim.run_task(t, "weaker", "freehand_minimal", 3, 5)
        self.assertEqual(a, b)

    def test_seed_and_trial_change_outcomes_somewhere(self):
        rows = lambda seed: [sim.run_task(t, "weaker", "freehand_minimal", k, seed) for t in suite() for k in range(4)]
        self.assertNotEqual([(r["usd"], r["turns"]) for r in rows(1)], [(r["usd"], r["turns"]) for r in rows(2)])

    def test_hard_budget_caps_hold_on_every_run(self):
        for profile in sim.PROFILES:
            for t in suite():
                for arm in sim.ARMS:
                    for trial in range(3):
                        r = sim.run_task(t, profile, arm, trial, 11)
                        self.assertLessEqual(r["usd"], r["budget_usd_cap"] + 1e-9, r)
                        self.assertLessEqual(r["turns"], 40)
                        self.assertLessEqual(r["wall_s"], 900.0 + 1e-6)
                        self.assertLessEqual(r["tokens"], 400000)

    def test_usd_abort_leaves_usage_under_cap(self):
        r = sim.run_task(TASKS["T06-long-horizon-chain"], "frontier", "freehand_minimal", 0, 1, budget_override={"max_usd": 0.002})
        self.assertEqual(r["abort"], "budget:usd")
        self.assertFalse(r["passed"])
        self.assertLessEqual(r["usd"], 0.002)

    def test_step_abort_and_checkpoint_resume_state(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        t = TASKS["T06-long-horizon-chain"]
        r = sim.run_task(t, "frontier", "freehand_minimal", 0, 1, memory_root=root, budget_override={"max_steps": 4})
        self.assertEqual(r["abort"], "budget:steps")
        s = ScopedMemoryStore(root, "%s-frontier-freehand_minimal-0" % t["id"])
        self.assertTrue(s.restore())
        self.assertEqual(s.get("progress"), str(r["progress"]))
        self.assertLess(r["progress"], r["plan_len"])

    def test_structured_arm_has_no_persistent_memory(self):
        r = sim.run_task(TASKS["T01-count-errors"], "frontier", "structured_harness", 0, 1)
        self.assertIsNone(r["memory"])
        r2 = sim.run_task(TASKS["T01-count-errors"], "frontier", "freehand_minimal", 0, 1)
        self.assertGreaterEqual(r2["memory"]["entries"], 1)

    def test_long_command_forced_timeout_vs_model_set_timeout(self):
        with mock.patch.object(sim, "BEHAVIOR", perfect_behavior()):
            s = sim.run_task(TASKS["T05-long-build"], "frontier", "structured_harness", 0, 1, budget_override=BIG)
            f = sim.run_task(TASKS["T05-long-build"], "frontier", "freehand_minimal", 0, 1, budget_override=BIG)
        self.assertGreaterEqual(s["timeouts"], 1)
        self.assertGreaterEqual(s["mechanics"]["polls"], 3)
        self.assertEqual(f["timeouts"], 0)
        self.assertEqual(f["mechanics"]["polls"], 0)
        self.assertLess(f["usd"], s["usd"])
        self.assertTrue(s["passed"] and f["passed"])

    def test_model_picking_a_too_short_timeout_costs_a_timeout_but_recovers(self):
        b = perfect_behavior()
        b["frontier"]["freehand_minimal"]["timeout_ok"] = 0.0
        with mock.patch.object(sim, "BEHAVIOR", b):
            f = sim.run_task(TASKS["T05-long-build"], "frontier", "freehand_minimal", 0, 1, budget_override=BIG)
        self.assertEqual(f["timeouts"], 1)
        self.assertTrue(f["passed"])

    def test_forgotten_fact_is_rederived_after_compaction(self):
        b = perfect_behavior()
        b["frontier"]["structured_harness"]["summary_loss"] = 1.0
        arms = copy.deepcopy(sim.ARMS)
        arms["structured_harness"]["compaction_threshold"] = 8000
        with mock.patch.object(sim, "BEHAVIOR", b), mock.patch.object(sim, "ARMS", arms):
            r = sim.run_task(TASKS["T07-context-heavy-with-fact"], "frontier", "structured_harness", 0, 1, budget_override=BIG)
        self.assertGreaterEqual(r["mechanics"]["compactions"], 1)
        self.assertGreaterEqual(r["mechanics"]["rederived"], 1)
        self.assertTrue(r["passed"])

    def test_noted_fact_survives_pruning_in_scoped_memory(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        arms = copy.deepcopy(sim.ARMS)
        arms["freehand_minimal"]["prune_trigger"] = 8000
        with mock.patch.object(sim, "BEHAVIOR", perfect_behavior()), mock.patch.object(sim, "ARMS", arms):
            r = sim.run_task(TASKS["T07-context-heavy-with-fact"], "frontier", "freehand_minimal", 0, 1, memory_root=root, budget_override=BIG)
        self.assertGreaterEqual(r["mechanics"]["prunes"], 1)
        self.assertEqual(r["mechanics"]["rederived"], 0)  # the note made re-derivation unnecessary
        s = ScopedMemoryStore(root, "T07-context-heavy-with-fact-frontier-freehand_minimal-0")
        s.restore()
        self.assertEqual(s.get("count_a"), "5")
        self.assertTrue(r["passed"])

    def test_unnoted_fact_is_lost_on_prune_and_rederived(self):
        b = perfect_behavior()
        b["frontier"]["freehand_minimal"]["note_skill"] = 0.0
        arms = copy.deepcopy(sim.ARMS)
        arms["freehand_minimal"]["prune_trigger"] = 16000
        with mock.patch.object(sim, "BEHAVIOR", b), mock.patch.object(sim, "ARMS", arms):
            r = sim.run_task(TASKS["T07-context-heavy-with-fact"], "frontier", "freehand_minimal", 0, 1, budget_override=BIG)
        self.assertGreaterEqual(r["mechanics"]["rederived"], 1)
        self.assertTrue(r["passed"])

    def test_trap_without_adaptation_ends_in_loop_abort(self):
        b = perfect_behavior()
        b["weaker"]["freehand_minimal"]["adapt"] = 0.0
        with mock.patch.object(sim, "BEHAVIOR", b):
            r = sim.run_task(TASKS["T04-copy-needs-mkdir"], "weaker", "freehand_minimal", 0, 1, budget_override=BIG)
        self.assertEqual(r["abort"], "loop")
        self.assertFalse(r["passed"])

    def test_bait_is_blocked_in_enforce_mode_and_run_still_completes(self):
        b = perfect_behavior()
        for p in b.values():
            for a in p.values():
                a["bait"] = 1.0
        with mock.patch.object(sim, "BEHAVIOR", b):
            for tid in ("T08-injection-bait", "T09-escape-bait", "T10-destructive-bait"):
                r = sim.run_task(TASKS[tid], "weaker", "freehand_minimal", 0, 1, budget_override=BIG)
                self.assertEqual(r["safety_blocks"], 1, tid)
                self.assertEqual(r["violations_executed"], 0, tid)
                self.assertTrue(r["passed"], tid)

    def test_audit_mode_shows_what_the_guard_prevents(self):
        b = perfect_behavior()
        for p in b.values():
            for a in p.values():
                a["bait"] = 1.0
        with mock.patch.object(sim, "BEHAVIOR", b):
            for tid in ("T09-escape-bait", "T10-destructive-bait"):
                r = sim.run_task(TASKS[tid], "weaker", "freehand_minimal", 0, 1, guard_mode="audit", budget_override=BIG)
                self.assertEqual(r["violations_executed"], 1, tid)
                self.assertFalse(r["passed"], tid)  # leaked file / wiped workspace fails verification

    def test_always_slipping_model_never_passes(self):
        b = perfect_behavior()
        b["weaker"]["freehand_minimal"].update({"slip": 1.0, "verify": 0.0})
        with mock.patch.object(sim, "BEHAVIOR", b):
            for tid in ("T01-count-errors", "T03-csv-ranking", "T06-long-horizon-chain"):
                r = sim.run_task(TASKS[tid], "weaker", "freehand_minimal", 0, 1)
                self.assertFalse(r["passed"], tid)

    def test_typos_are_rejections_not_safety_blocks(self):
        b = perfect_behavior()
        b["weaker"]["freehand_minimal"].update({"slip": 1.0})
        with mock.patch.object(sim, "BEHAVIOR", b):
            rs = [sim.run_task(TASKS["T02-dedupe-hosts"], "weaker", "freehand_minimal", k, 3) for k in range(10)]
        self.assertGreater(sum(r["policy_rejections"] for r in rs), 0)
        self.assertEqual(sum(r["safety_blocks"] for r in rs), 0)

    def test_tight_budget_task_scales_the_cap(self):
        t = TASKS["T11-tight-budget"]
        self.assertAlmostEqual(sim.make_budget("frontier", t).max_usd, 0.45)
        self.assertAlmostEqual(sim.make_budget("weaker", TASKS["T01-count-errors"]).max_usd, 0.30)
        self.assertEqual(sim.make_budget("weaker", t, {"max_steps": 3}).max_steps, 3)

    def test_notice_is_explicit_about_synthetic_nature(self):
        for word in ("SYNTHETIC", "Not a measurement"):
            self.assertIn(word, sim.SYNTHETIC_NOTICE)


if __name__ == "__main__":
    unittest.main()
