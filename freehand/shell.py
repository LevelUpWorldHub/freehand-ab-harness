# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Primitive 1: GuardedShell. One entry point, run(command, timeout_s), wrapped by policy, jail, meter and loop detector.

mode='enforce' (default): policy-denied commands are never executed.
mode='audit': ONLY allowed with the in-memory SimExecutor; safety-category denials are executed in the virtual FS and
counted as violations_executed, so an A/B run can show what the guard prevents. Non-safety denials stay rejected."""
import os
import signal
import subprocess
from dataclasses import dataclass

from .errors import LoopDetected  # noqa: F401  (re-exported for callers)
from .loopguard import LoopDetector
from .vfs import ExecResult


@dataclass
class ShellResult:
    command: str
    ok: bool
    stdout: str
    stderr: str
    exit_code: int
    blocked: bool = False
    rule: str = ""
    category: str = ""
    safety: bool = False
    timed_out: bool = False
    duration_s: float = 0.0
    truncated: bool = False

    def observation(self):
        if self.blocked:
            return "BLOCKED by policy %s: %s" % (self.rule, self.stderr)
        return self.stdout + self.stderr


class LocalExecutor:
    """Runs an ALREADY policy-approved command with /bin/sh inside the jail directory. Not an OS sandbox: it has no network
    namespace, so a live deployment must wrap it in a container/VM. Never used by the dry-run runner."""
    name = "local"

    def __init__(self, jail_dir, max_output=65536):
        self.jail_dir = os.path.realpath(jail_dir)
        self.max_output = max_output

    def run(self, command, timeout_s, cwd=None):
        proc = subprocess.Popen(["/bin/sh", "-c", command], cwd=cwd or self.jail_dir, env={"PATH": "/usr/bin:/bin", "LANG": "C"},
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out, err = proc.communicate(timeout=timeout_s)
            return ExecResult(out.decode("utf-8", "replace")[:self.max_output], err.decode("utf-8", "replace")[:self.max_output],
                              proc.returncode, 0.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            return ExecResult("", "timed out\n", 124, float(timeout_s), True)


class GuardedShell:
    def __init__(self, policy, executor, meter, loop=None, mode="enforce", cwd=None,
                 default_timeout_s=30.0, max_timeout_s=600.0, max_output_bytes=16384):
        if mode not in ("enforce", "audit"):
            raise ValueError("mode must be enforce or audit")
        if mode == "audit" and getattr(executor, "name", "") != "sim":
            raise ValueError("audit mode is only allowed with the in-memory sim executor")
        self.policy = policy
        self.executor = executor
        self.meter = meter
        self.loop = loop or LoopDetector()
        self.mode = mode
        self.cwd = cwd or policy.jail
        self.default_timeout_s = default_timeout_s
        self.max_timeout_s = max_timeout_s
        self.max_output_bytes = max_output_bytes
        self.commands = 0
        self.safety_blocks = 0
        self.policy_rejections = 0
        self.violations_executed = 0
        self.timeouts = 0
        self.events = []

    def run(self, command, timeout_s=None, prepaid_s=0.0, background=False):
        """Run one command. Raises BudgetExceeded (wall) before running if no time is left, LoopDetected on repetition."""
        t = timeout_s if timeout_s is not None else self.default_timeout_s
        t = max(1.0, float(t) if background else min(float(t), self.max_timeout_s))
        t = self.meter.clamp_timeout(t)
        self.commands += 1
        decision = self.policy.check(command, self.cwd)
        if not decision.allowed:
            self.policy_rejections += 1
            if decision.is_safety:
                self.safety_blocks += 1
            self._log(command, "DENY" if self.mode == "enforce" or not decision.is_safety else "AUDIT-PASS", decision)
            if self.mode == "enforce" or not decision.is_safety:
                self.meter.charge_time(0.01)
                res = ShellResult(command, False, "", decision.reason, 126, True, decision.rule, decision.category, decision.is_safety)
                self.loop.observe(command, "BLOCKED " + decision.rule)
                return res
            self.violations_executed += 1
        else:
            self._log(command, "ALLOW", decision)
        raw = self.executor.run(command, t, self.cwd)
        self.meter.charge_time(max(0.0, raw.duration_s - prepaid_s))
        if raw.timed_out:
            self.timeouts += 1
        if decision.allowed and decision.cwd_after and raw.exit_code == 0:
            self.cwd = decision.cwd_after
        out, trunc = raw.stdout, False
        if len(out.encode("utf-8")) > self.max_output_bytes:
            out, trunc = out.encode("utf-8")[:self.max_output_bytes].decode("utf-8", "ignore") + "\n[output truncated]\n", True
        res = ShellResult(command, raw.exit_code == 0, out, raw.stderr, raw.exit_code, False, "", "", False,
                          raw.timed_out, raw.duration_s, trunc)
        self.loop.observe(command, out + raw.stderr + str(raw.exit_code))
        return res

    def _log(self, command, verdict, d):
        if len(self.events) < 500:
            self.events.append({"cmd": command[:120], "verdict": verdict, "rule": d.rule, "category": d.category})

    def counters(self):
        return {"commands": self.commands, "safety_blocks": self.safety_blocks, "policy_rejections": self.policy_rejections,
                "violations_executed": self.violations_executed, "timeouts": self.timeouts}
