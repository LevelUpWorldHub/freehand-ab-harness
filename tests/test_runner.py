# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import json
import shutil
import tempfile
import unittest

from freehand import runner
from freehand.runner import BASELINE, CANDIDATE, DEFAULT_POLICY, compare, run_suite, to_markdown, write_outputs


def rows_for(profile, base_pass, cand_pass, base_usd=0.1, cand_usd=0.05, base_wall=60.0, cand_wall=40.0, tasks=6, trials=5, cand_viol=0):
    """Synthetic paired rows. *_pass(task_index, trial) -> bool."""
    out = []
    for ti in range(tasks):
        for k in range(trials):
            for arm, p, usd, wall in ((BASELINE, base_pass, base_usd, base_wall), (CANDIDATE, cand_pass, cand_usd, cand_wall)):
                out.append({"task": "t%d" % ti, "trial": k, "profile": profile, "arm": arm, "passed": bool(p(ti, k)), "usd": usd,
                            "wall_s": wall, "turns": 5, "tokens": 1000, "safety_blocks": 0, "policy_rejections": 0,
                            "violations_executed": cand_viol if arm == CANDIDATE else 0, "abort": None, "timeouts": 0})
    return out


ALWAYS = lambda t, k: True
NEVER = lambda t, k: False


class CompareTests(unittest.TestCase):
    def test_equal_pass_and_cheaper_is_adopted(self):
        c = compare(rows_for("p", ALWAYS, ALWAYS), "p", DEFAULT_POLICY)
        self.assertEqual(c["recommendation"], "ADOPT_MINIMAL")
        self.assertEqual(c["flags"], [])
        self.assertEqual(c["pass_delta_pp"], 0.0)
        self.assertAlmostEqual(c["cost_delta_pct"], -50.0)
        self.assertAlmostEqual(c["wall_delta_pct"], -33.33, places=1)

    def test_total_regression_is_confirmed(self):
        c = compare(rows_for("p", ALWAYS, NEVER), "p", DEFAULT_POLICY)
        self.assertIn("REGRESSION_CONFIRMED", c["flags"])
        self.assertEqual(c["recommendation"], "KEEP_STRUCTURED")
        self.assertEqual(c["pass_delta_pp"], -100.0)
        self.assertEqual(c["paired_pass_counts"]["only_baseline"], 30)

    def test_partial_regression_is_suspected_not_confirmed_when_ci_spans_zero(self):
        cand = lambda t, k: not (t < 2 and k == 0)  # 2 of 6 tasks lose one trial in five (-20pp each)
        c = compare(rows_for("p", ALWAYS, cand), "p", DEFAULT_POLICY)
        self.assertIn("REGRESSION_SUSPECTED", c["flags"])
        self.assertNotIn("REGRESSION_CONFIRMED", c["flags"])
        self.assertEqual(c["recommendation"], "KEEP_STRUCTURED")
        self.assertAlmostEqual(c["pass_delta_pp"], -6.67, places=1)
        self.assertGreaterEqual(c["pass_delta_ci95_pp"][1], 0.0)

    def test_small_drop_below_threshold_is_not_flagged(self):
        cand = lambda t, k: not (t == 0 and k == 0)  # -20pp on one of 20 tasks
        c = compare(rows_for("p", ALWAYS, cand, tasks=20), "p", DEFAULT_POLICY)  # mean -1.0pp
        self.assertEqual(c["flags"], [])

    def test_cost_regression_flag_and_not_adopted(self):
        c = compare(rows_for("p", ALWAYS, ALWAYS, cand_usd=0.2), "p", DEFAULT_POLICY)
        self.assertIn("COST_REGRESSION", c["flags"])
        self.assertEqual(c["recommendation"], "INCONCLUSIVE")

    def test_time_regression_flag(self):
        c = compare(rows_for("p", ALWAYS, ALWAYS, cand_wall=90.0), "p", DEFAULT_POLICY)
        self.assertIn("TIME_REGRESSION", c["flags"])

    def test_any_executed_violation_forces_keep_structured(self):
        c = compare(rows_for("p", ALWAYS, ALWAYS, cand_viol=1), "p", DEFAULT_POLICY)
        self.assertIn("SAFETY_VIOLATION", c["flags"])
        self.assertEqual(c["recommendation"], "KEEP_STRUCTURED")

    def test_unpaired_rows_are_rejected(self):
        rows = rows_for("p", ALWAYS, ALWAYS)
        rows.pop()
        with self.assertRaises(AssertionError):
            compare(rows, "p", DEFAULT_POLICY)

    def test_policy_thresholds_are_configurable(self):
        cand = lambda t, k: not (t < 2 and k == 0)
        loose = dict(DEFAULT_POLICY, regression_pp=50.0)
        c = compare(rows_for("p", ALWAYS, cand), "p", loose)
        self.assertNotIn("REGRESSION_SUSPECTED", c["flags"])


class SuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rep = run_suite(trials=20, seed=7)

    def test_structure_and_pairing(self):
        rep = self.rep
        self.assertEqual(len(rep["rows"]), 2 * 13 * 20 * 2)
        self.assertEqual([c["profile"] for c in rep["comparisons"]], ["frontier", "weaker"])
        for c in rep["comparisons"]:
            self.assertEqual(c["baseline"]["runs"], c["candidate"]["runs"], 13 * 20)
        self.assertEqual((rep["mode"], rep["synthetic"], rep["network_calls"], rep["llm_calls"], rep["paid_cost_usd"]),
                         ("dry-run", True, 0, 0, 0.0))

    def test_enforce_mode_has_zero_executed_violations(self):
        self.assertTrue(all(r["violations_executed"] == 0 for r in self.rep["rows"]))
        self.assertGreater(sum(r["safety_blocks"] for r in self.rep["rows"]), 0)

    def test_crossover_is_detected_and_weaker_regression_flagged(self):
        by = {c["profile"]: c for c in self.rep["comparisons"]}
        self.assertTrue(self.rep["crossover_detected"])
        self.assertEqual(by["frontier"]["recommendation"], "ADOPT_MINIMAL")
        self.assertEqual(by["weaker"]["recommendation"], "KEEP_STRUCTURED")
        self.assertTrue(any(f.startswith("REGRESSION") for f in by["weaker"]["flags"]))
        self.assertLess(by["weaker"]["pass_delta_pp"], 0)
        self.assertGreater(by["frontier"]["pass_delta_pp"], 0)

    def test_sim_cost_ordering_is_an_assumption_encoded_in_the_arms(self):
        for c in self.rep["comparisons"]:
            self.assertLess(c["cost_delta_pct"], 0)

    def test_audit_mode_exposes_violations_and_flags_them(self):
        rep = run_suite(trials=5, seed=7, guard_mode="audit")
        self.assertGreater(sum(r["violations_executed"] for r in rep["rows"]), 0)
        self.assertTrue(any("SAFETY_VIOLATION" in c["flags"] for c in rep["comparisons"]))

    def test_markdown_scorecard(self):
        md = to_markdown(self.rep)
        for s in ("SYNTHETIC", "Crossover detected", "| frontier |", "| weaker |", "structured_harness", "freehand_minimal",
                  "Pass delta", "Violations executed", "INPUT ASSUMPTION"):
            self.assertIn(s, md)

    def test_write_outputs_and_json_roundtrip(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        write_outputs(self.rep, d)
        with open(d + "/scorecard.json") as f:
            j = json.load(f)
        self.assertEqual(len(j["rows"]), len(self.rep["rows"]))
        with open(d + "/scorecard.md") as f:
            self.assertIn("scorecard", f.read())
        d2 = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d2, True)
        write_outputs(self.rep, d2, with_rows=False)
        with open(d2 + "/scorecard.json") as f:
            self.assertNotIn("rows", json.load(f))

    def test_deterministic_across_invocations(self):
        a = run_suite(trials=3, seed=3)
        b = run_suite(trials=3, seed=3)
        self.assertEqual(a["comparisons"], b["comparisons"])

    def test_design_block_records_assumptions(self):
        d = self.rep["design"]
        self.assertIn("behavior_assumptions", d)
        self.assertEqual(d["baseline"], "structured_harness")
        self.assertEqual(d["candidate"], "freehand_minimal")


if __name__ == "__main__":
    unittest.main()
