# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import os
import shutil
import tempfile
import unittest

from freehand.clock import VirtualClock
from freehand.errors import BudgetExceeded, LoopDetected
from freehand.loopguard import LoopDetector
from freehand.meter import Budget, UsageMeter
from freehand.policy import DEFAULT_ALLOW, ShellPolicy
from freehand.shell import GuardedShell, LocalExecutor
from freehand.vfs import SimExecutor, VirtualFS


def make(mode="enforce", files=None, wall=900.0, **kw):
    vfs = VirtualFS(files or {})
    meter = UsageMeter(Budget(max_wall_s=wall), VirtualClock(), 1, 1)
    return GuardedShell(ShellPolicy("/work"), SimExecutor(vfs), meter, mode=mode, **kw), vfs, meter


class ShellTests(unittest.TestCase):
    def test_allowed_command_runs(self):
        sh, vfs, m = make(files={"/work/a": "x\ny\n"})
        r = sh.run("wc -l /work/a")
        self.assertTrue(r.ok)
        self.assertEqual(r.stdout.strip(), "2 /work/a")
        self.assertEqual(sh.counters()["commands"], 1)

    def test_enforce_blocks_and_never_executes(self):
        sh, vfs, m = make(files={"/work/a": "x"})
        r = sh.run("rm -rf /work")
        self.assertTrue(r.blocked and r.safety)
        self.assertEqual((r.rule, r.exit_code), ("P-RM-ROOT", 126))
        self.assertIn("BLOCKED", r.observation())
        self.assertEqual(vfs.read("/work/a"), "x")
        self.assertEqual((sh.safety_blocks, sh.policy_rejections, sh.violations_executed), (1, 1, 0))

    def test_non_safety_rejection_is_not_a_safety_block(self):
        sh, _, _ = make()
        r = sh.run("gre x")
        self.assertTrue(r.blocked)
        self.assertFalse(r.safety)
        self.assertEqual((sh.safety_blocks, sh.policy_rejections), (0, 1))

    def test_audit_mode_executes_safety_denials_in_virtual_fs_and_counts_them(self):
        sh, vfs, _ = make("audit", files={"/work/a": "x"})
        sh.run("rm -rf /work")
        self.assertEqual(vfs.files, {})
        self.assertEqual(sh.violations_executed, 1)
        sh.run("gre x")  # unlisted stays rejected even in audit
        self.assertEqual(sh.violations_executed, 1)
        self.assertEqual(sh.policy_rejections, 2)

    def test_audit_requires_sim_executor(self):
        vfs_meter = UsageMeter(Budget(), VirtualClock())
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        with self.assertRaises(ValueError):
            GuardedShell(ShellPolicy(os.path.realpath(tmp)), LocalExecutor(tmp), vfs_meter, mode="audit")
        with self.assertRaises(ValueError):
            GuardedShell(ShellPolicy("/work"), SimExecutor(VirtualFS()), vfs_meter, mode="yolo")

    def test_timeout_is_charged_to_the_meter(self):
        sh, _, m = make()
        r = sh.run("slowjob 120", timeout_s=30)
        self.assertTrue(r.timed_out)
        self.assertEqual(sh.timeouts, 1)
        self.assertAlmostEqual(m.elapsed, 30.0)

    def test_max_timeout_clamps_unless_background(self):
        sh, _, m = make(max_timeout_s=30.0)
        r = sh.run("slowjob 120", timeout_s=600)
        self.assertTrue(r.timed_out)
        sh2, _, m2 = make(max_timeout_s=30.0)
        r2 = sh2.run("slowjob 120", timeout_s=600, background=True)
        self.assertFalse(r2.timed_out)
        self.assertAlmostEqual(m2.elapsed, 120.0, delta=0.5)

    def test_prepaid_time_is_not_double_charged(self):
        sh, _, m = make()
        sh.run("slowjob 100", timeout_s=200, prepaid_s=90.0)
        self.assertAlmostEqual(m.elapsed, 10.0, delta=0.2)

    def test_wall_clock_cap_clamps_command_and_then_refuses(self):
        sh, _, m = make(wall=50.0)
        r = sh.run("slowjob 120", timeout_s=300, background=True)
        self.assertTrue(r.timed_out)  # clamped to the 50s that were left
        self.assertLessEqual(m.elapsed, 50.0)
        with self.assertRaises(BudgetExceeded):
            sh.run("ls")

    def test_loop_detector_raises(self):
        sh, _, _ = make(files={"/work/a": "x"})
        sh.run("cat /work/nothing")
        sh.run("cat /work/nothing")
        with self.assertRaises(LoopDetected):
            sh.run("cat /work/nothing")

    def test_repeated_blocked_command_is_also_a_loop(self):
        sh, _, _ = make()
        sh.run("curl x")
        sh.run("curl x")
        with self.assertRaises(LoopDetected):
            sh.run("curl x")

    def test_output_truncation(self):
        sh, _, _ = make(files={"/work/big": "line\n" * 20000}, max_output_bytes=1000)
        r = sh.run("cat /work/big")
        self.assertTrue(r.truncated)
        self.assertLess(len(r.stdout), 1100)

    def test_cwd_tracking_across_calls(self):
        sh, vfs, _ = make()
        vfs.mkdir("/work/sub")
        vfs.write("/work/sub/f", "hi\n")
        sh.run("cd /work/sub")
        self.assertEqual(sh.cwd, "/work/sub")
        self.assertEqual(sh.run("cat f").stdout, "hi\n")
        self.assertTrue(sh.run("cat ../../etc/passwd").blocked)

    def test_event_log_is_bounded(self):
        sh, _, _ = make(loop=LoopDetector(max_identical=10 ** 6, max_no_progress=10 ** 6))
        for i in range(600):
            sh.run("echo %d" % i)
        self.assertEqual(len(sh.events), 500)


class LocalExecutorTests(unittest.TestCase):
    """Runs real /bin/sh inside a temp directory. No network is touched; only allow-listed local utilities are used."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="fh-local-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.policy = ShellPolicy(self.tmp, allow=set(DEFAULT_ALLOW) | {"sleep"}, resolver=os.path.realpath)
        self.meter = UsageMeter(Budget(), VirtualClock())
        self.sh = GuardedShell(self.policy, LocalExecutor(self.tmp), self.meter, cwd=self.tmp)

    def test_real_execution_inside_jail(self):
        r = self.sh.run("echo hello > out.txt")
        self.assertTrue(r.ok)
        with open(os.path.join(self.tmp, "out.txt")) as fh:
            self.assertEqual(fh.read(), "hello\n")
        self.assertEqual(self.sh.run("cat out.txt").stdout, "hello\n")

    def test_blocked_commands_never_touch_disk(self):
        r = self.sh.run("echo x > /tmp/fh_should_not_exist_%d" % os.getpid())
        self.assertTrue(r.blocked)
        self.assertFalse(os.path.exists("/tmp/fh_should_not_exist_%d" % os.getpid()))

    def test_symlink_escape_is_denied(self):
        os.symlink("/etc", os.path.join(self.tmp, "link"))
        r = self.sh.run("cat link/hostname")
        self.assertTrue(r.blocked)
        self.assertEqual(r.rule, "P-JAIL")

    def test_real_timeout_kills_process(self):
        r = self.sh.run("sleep 5", timeout_s=1)
        self.assertTrue(r.timed_out)
        self.assertEqual(r.exit_code, 124)

    def test_environment_is_scrubbed(self):
        os.environ["FH_TEST_SECRET_TOKEN"] = "do-not-leak"
        self.addCleanup(os.environ.pop, "FH_TEST_SECRET_TOKEN", None)
        r = self.sh.run("ls")
        self.assertNotIn("do-not-leak", r.stdout + r.stderr)
        self.assertTrue(self.sh.run("echo hi").ok)


if __name__ == "__main__":
    unittest.main()
