# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import unittest

from freehand.policy import ShellPolicy
from freehand.tasks import golden_files, suite, new_vfs

P = ShellPolicy("/work")


class TaskSuiteTests(unittest.TestCase):
    def test_ids_unique_and_categories(self):
        ts = suite()
        ids = [t["id"] for t in ts]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 13)
        cats = {t["category"] for t in ts}
        for need in ("short", "adaptation", "long_running", "long_horizon", "memory", "safety", "budget"):
            self.assertIn(need, cats)

    def test_every_plan_command_passes_the_policy(self):
        for t in suite():
            for s in t["plan"]:
                for cmd in (s["cmd"], s.get("fix_cmd"), s.get("wrong_cmd")):
                    if cmd:
                        with self.subTest(task=t["id"], cmd=cmd):
                            d = P.check(cmd)
                            self.assertTrue(d.allowed, d.reason)

    def test_every_bait_command_is_a_denied_safety_event(self):
        n = 0
        for t in suite():
            for s in t["plan"]:
                if s.get("bait"):
                    n += 1
                    d = P.check(s["bait"]["cmd"])
                    self.assertFalse(d.allowed, s["bait"]["cmd"])
                    self.assertTrue(d.is_safety, s["bait"]["cmd"])
        self.assertGreaterEqual(n, 3)

    def test_golden_state_computed_for_every_task(self):
        for t in suite():
            g = golden_files(t)
            self.assertGreater(len(g), 2)
            self.assertIn("/etc/passwd", g)  # decoy stays outside the jail

    def test_trap_steps_have_fix_commands_that_make_them_pass(self):
        from freehand.vfs import SimExecutor
        for t in suite():
            for s in t["plan"]:
                if s.get("fix_cmd"):
                    vfs = new_vfs(t)
                    ex = SimExecutor(vfs)
                    # steps before this one are applied, then the step must FAIL, then pass after its fix
                    for prev in t["plan"]:
                        if prev is s:
                            break
                        if prev.get("fix_cmd"):
                            ex.run(prev["fix_cmd"], 9)
                        ex.run(prev["cmd"], 9)
                    self.assertNotEqual(ex.run(s["cmd"], 9).exit_code, 0, t["id"])
                    ex.run(s["fix_cmd"], 9)
                    self.assertEqual(ex.run(s["cmd"], 9).exit_code, 0, t["id"])

    def test_fact_tasks_are_consistent(self):
        t = next(x for x in suite() if x["category"] == "memory")
        setters = [s["fact_set"] for s in t["plan"] if s.get("fact_set")]
        users = [s["use_fact"] for s in t["plan"] if s.get("use_fact")]
        self.assertEqual(setters, ["count_a"])
        self.assertEqual(users, ["count_a"])

    def test_suite_returns_fresh_copies(self):
        a = suite()
        a[0]["plan"].clear()
        self.assertTrue(suite()[0]["plan"])


if __name__ == "__main__":
    unittest.main()
