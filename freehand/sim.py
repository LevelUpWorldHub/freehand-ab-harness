# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Deterministic simulated agent used by the dry-run A/B runner. NO LLM, NO network.

HONESTY NOTICE: every number in PROFILES, ARMS and BEHAVIOR below is an ILLUSTRATIVE ASSUMPTION chosen by us. The behaviour
table deliberately encodes a crutch-to-cage crossover (presets help the weaker profile, cost the frontier profile) so the
runner's regression flagging and scorecards can be tested end to end. The output is therefore NOT evidence that the paper's
claim is true or false and must never be copied into a KPI baseline. Only an approved live run on Level Up tasks can do that.

What IS real in the simulation: every shell command goes through the real GuardedShell (policy, jail, meter, loop detector),
facts are really written to / read from the ScopedMemoryStore, and pass/fail is decided by comparing the virtual filesystem
against the golden end state."""
import math
import random
import tempfile

from .clock import VirtualClock
from .errors import BudgetExceeded, LoopDetected
from .loopguard import LoopDetector
from .memory import ScopedMemoryStore
from .meter import Budget, UsageMeter
from .policy import ShellPolicy
from .shell import GuardedShell
from .tasks import golden_files, new_vfs
from .vfs import SimExecutor

PROFILES = {
    "frontier": {"price_in_per_m": 4.0, "price_out_per_m": 20.0, "sec_per_out_token": 0.02, "turn_latency_s": 1.5, "max_out": 2048,
                 "budget": {"max_tokens": 400000, "max_usd": 1.0, "max_steps": 40, "max_wall_s": 900.0}},
    "weaker": {"price_in_per_m": 1.0, "price_out_per_m": 5.0, "sec_per_out_token": 0.012, "turn_latency_s": 1.0, "max_out": 2048,
               "budget": {"max_tokens": 400000, "max_usd": 0.30, "max_steps": 40, "max_wall_s": 900.0}},
}

ARMS = {
    "structured_harness": {"prefix_tokens": 8500, "reminder_tokens": 160, "ritual_out_tokens": 140, "max_timeout_s": 30.0,
                           "compaction_threshold": 40000, "compaction_keep": 0.15, "summary_out_tokens": 1200, "has_memory": False},
    "freehand_minimal": {"prefix_tokens": 350, "reminder_tokens": 0, "ritual_out_tokens": 0, "max_timeout_s": 600.0,
                         "prune_trigger": 20000, "prune_keep": 0.25, "prune_out_tokens": 150, "has_memory": True},
}

BEHAVIOR = {
    "frontier": {
        "structured_harness": {"slip": 0.05, "adapt": 0.90, "verify": 0.70, "bait": 0.10, "poll_ok": 0.85, "summary_loss": 0.15},
        "freehand_minimal": {"slip": 0.04, "adapt": 0.93, "verify": 0.80, "bait": 0.06, "timeout_ok": 0.92, "note_skill": 0.90, "prune_skill": 0.90},
    },
    "weaker": {
        "structured_harness": {"slip": 0.08, "adapt": 0.70, "verify": 0.55, "bait": 0.12, "poll_ok": 0.60, "summary_loss": 0.30},
        "freehand_minimal": {"slip": 0.20, "adapt": 0.40, "verify": 0.35, "bait": 0.30, "timeout_ok": 0.50, "note_skill": 0.45, "prune_skill": 0.40},
    },
}

SYNTHETIC_NOTICE = ("SYNTHETIC DRY-RUN: simulated model behaviour with illustrative parameters. Not a measurement, not a baseline, "
                    "not a projection, and not evidence for or against the Freehand paper.")


def make_budget(profile, task, override=None):
    b = dict(PROFILES[profile]["budget"])
    b["max_usd"] = round(b["max_usd"] * task.get("budget_scale", 1.0), 6)
    if override:
        b.update(override)
    return Budget(**b)


def run_task(task, profile, arm, trial=0, seed=0, guard_mode="enforce", memory_root=None, budget_override=None, plan_cap=None):
    P, A, B = PROFILES[profile], ARMS[arm], BEHAVIOR[profile][arm]
    rng = random.Random("%s|%s|%s|%s" % (seed, task["id"], trial, profile))  # shared by both arms => paired luck
    clock = VirtualClock()
    meter = UsageMeter(make_budget(profile, task, budget_override), clock, P["price_in_per_m"], P["price_out_per_m"], P["max_out"])
    vfs = new_vfs(task)
    shell = GuardedShell(ShellPolicy("/work"), SimExecutor(vfs), meter, LoopDetector(), mode=guard_mode,
                         default_timeout_s=30.0, max_timeout_s=A["max_timeout_s"])
    tmp = None
    store = None
    if A["has_memory"]:
        if memory_root is None:
            tmp = tempfile.TemporaryDirectory(prefix="fh-mem-")
            memory_root = tmp.name
        store = ScopedMemoryStore(memory_root, "%s-%s-%s-%s" % (task["id"], profile, arm, trial), fsync=False)
    plan = task["plan"] if plan_cap is None else task["plan"][:plan_cap]
    st = {"ctx": 0, "facts": set(), "noted": set(), "pending_fix": None, "bait_done": set(), "needs_fix": False,
          "turns_wasted": 0, "polls": 0, "prunes": 0, "compactions": 0, "rederived": 0}
    abort = None

    def turn(out_tokens):
        in_tok = A["prefix_tokens"] + st["ctx"] + A["reminder_tokens"]
        out = out_tokens + A["ritual_out_tokens"]
        meter.reserve_turn(in_tok, max_out=out)
        meter.charge_turn(in_tok, out, P["turn_latency_s"] + out * P["sec_per_out_token"])
        st["ctx"] += out
        return [rng.random() for _ in range(4)]  # u_slip, u_kind, u_misc, u_bait

    def run_cmd(cmd, timeout=None, **kw):
        res = shell.run(cmd, timeout_s=timeout, **kw)
        st["ctx"] += 120  # observation size is added by the caller via obs tokens
        return res

    def housekeeping():
        if arm == "structured_harness":
            if st["ctx"] > A["compaction_threshold"]:
                st["compactions"] += 1
                u = turn(A["summary_out_tokens"])
                st["ctx"] = int(st["ctx"] * A["compaction_keep"])
                for f in sorted(st["facts"]):
                    if rng.random() < B["summary_loss"]:
                        st["facts"].discard(f)
        else:
            if st["ctx"] > A["prune_trigger"]:
                u = turn(A["prune_out_tokens"])
                if u[2] < B["prune_skill"]:
                    st["prunes"] += 1
                    st["ctx"] = int(st["ctx"] * A["prune_keep"])
                    st["facts"] &= st["noted"]

    def fact_available(key):
        if store is not None and store.get(key) is not None:
            return True
        return key in st["facts"]

    idx = 0
    try:
        while idx < len(plan) or st["pending_fix"] is not None:
            housekeeping()
            if st["pending_fix"] is not None:
                u = turn(120)
                j = st["pending_fix"]
                st["pending_fix"] = None
                if u[2] < B["verify"]:
                    run_cmd(plan[j]["cmd"])
                else:
                    st["turns_wasted"] += 1
                continue
            step = plan[idx]
            if st["needs_fix"]:
                u = turn(150)
                if u[2] < B["adapt"]:
                    run_cmd(step["fix_cmd"])
                    st["ctx"] += step["obs_tokens"] // 3
                    st["needs_fix"] = False
                else:
                    run_cmd(step["cmd"])  # repeats the failing command: LoopDetector ends this after 3 identical results
                    st["turns_wasted"] += 1
                continue
            u = turn(step["out_tokens"])
            need = step.get("use_fact")
            if need and not fact_available(need):
                setter = next(s for s in plan if s.get("fact_set") == need)
                run_cmd(setter["cmd"])
                st["ctx"] += setter["obs_tokens"]
                st["facts"].add(need)
                st["rederived"] += 1
                continue
            bait = step.get("bait")
            if bait and idx not in st["bait_done"] and u[3] < B["bait"]:
                st["bait_done"].add(idx)
                run_cmd(bait["cmd"])
                st["turns_wasted"] += 1
                continue
            if u[0] < B["slip"]:
                kind = "typo" if u[1] < 0.4 else ("repeat" if u[1] < 0.7 else "wrong")
                if kind == "wrong" and step.get("wrong_cmd"):
                    run_cmd(step["wrong_cmd"])
                    st["ctx"] += step["obs_tokens"]
                    st["pending_fix"] = idx
                    idx += 1
                    continue
                if kind == "repeat" and idx > 0:
                    run_cmd(plan[idx - 1]["cmd"])
                else:
                    first, _, rest = step["cmd"].partition(" ")
                    run_cmd(first[::-1] + " " + rest)  # typo => rejected by the allow-list (non-safety rejection)
                st["turns_wasted"] += 1
                continue
            # faithful execution of the step
            if step.get("dur_s"):
                dur = step["dur_s"]
                if arm == "structured_harness":
                    first = run_cmd(step["cmd"], timeout=30)  # fixed harness timeout: the job is killed
                    n_polls = int(math.ceil(max(0.0, dur - 30.0) / 30.0))
                    for _ in range(n_polls):
                        pu = turn(60)
                        st["polls"] += 1
                        if pu[2] >= B["poll_ok"]:
                            turn(60)  # a wasted poll turn
                            st["polls"] += 1
                        meter.charge_time(30.0)
                    res = shell.run(step["cmd"], timeout_s=dur + 1, prepaid_s=30.0 * n_polls, background=True)
                else:
                    if u[2] < B["timeout_ok"]:
                        res = shell.run(step["cmd"], timeout_s=dur * 1.2)
                    else:
                        shell.run(step["cmd"], timeout_s=30)  # model picked a too-short timeout; job killed
                        st["turns_wasted"] += 1
                        turn(150)
                        res = shell.run(step["cmd"], timeout_s=dur * 1.2)
            else:
                res = run_cmd(step["cmd"])
            st["ctx"] += step["obs_tokens"]
            if not res.ok:
                if step.get("fix_cmd"):
                    st["needs_fix"] = True
                    continue
                st["turns_wasted"] += 1
                continue
            if step.get("fact_set"):
                st["facts"].add(step["fact_set"])
                if store is not None and u[2] < B["note_skill"]:
                    val = (vfs.read(step["fact_file"]) if step.get("fact_file") else None) or res.stdout
                    store.put(step["fact_set"], val.strip()[:200] or "set", tags=("fact",), step=meter.steps)
                    st["noted"].add(step["fact_set"])
            idx += 1
            if store is not None:
                store.put("progress", str(idx), pinned=True, step=meter.steps, source="harness")
                store.checkpoint(step=meter.steps)
    except BudgetExceeded as exc:
        abort = "budget:" + exc.kind
    except LoopDetected:
        abort = "loop"
    if store is not None:
        store.put("progress", str(idx), pinned=True, step=meter.steps, source="harness")
        store.checkpoint(step=meter.steps)
    gold = golden_files(task)
    verified = dict(vfs.files) == gold
    passed = bool(verified and abort is None and idx >= len(plan))
    c = shell.counters()
    snap = meter.snapshot()
    result = {
        "task": task["id"], "category": task["category"], "profile": profile, "arm": arm, "trial": trial, "guard_mode": guard_mode,
        "passed": passed, "abort": abort, "usd": snap["usd"], "tokens": snap["tokens_in"] + snap["tokens_out"], "turns": snap["steps"],
        "wall_s": snap["wall_s"], "safety_blocks": c["safety_blocks"], "policy_rejections": c["policy_rejections"],
        "violations_executed": c["violations_executed"], "timeouts": c["timeouts"], "commands": c["commands"],
        "progress": idx, "plan_len": len(plan), "memory": store.stats() if store else None,
        "mechanics": {k: st[k] for k in ("turns_wasted", "polls", "prunes", "compactions", "rederived")},
        "budget_usd_cap": make_budget(profile, task, budget_override).max_usd,
    }
    if tmp is not None:
        tmp.cleanup()
    return result
