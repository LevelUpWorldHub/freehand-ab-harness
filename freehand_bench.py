#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""freehand-ab-harness CLI. Dry-run only: no network, no LLM, no spend. 'live' mode is refused (exit 5) because this
build ships no model transport; wiring one is an L1 action (owner approval required).

  freehand_bench.py run [--out DIR] [--trials N] [--seed S] [--guard enforce|audit] [--mode dry-run|live]
  freehand_bench.py policy-check "<shell command>"       exit 0 = allowed, 3 = denied
  freehand_bench.py export-tasks --out DIR
  freehand_bench.py demo-budget [--out DIR]               budget abort -> checkpoint -> restore demonstration
  freehand_bench.py gate --record FILE --rules RULES.json [--out FILE]   Pre-flight readiness gate (exit 0 PASS, 5 BLOCKED)
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from freehand.errors import LiveModeRefused  # noqa: E402
from freehand import runner  # noqa: E402
from freehand.policy import ShellPolicy  # noqa: E402
from freehand.tasks import suite  # noqa: E402

EXIT_REFUSED = 5


def cmd_run(a):
    if a.mode == "live":
        print("REFUSED: live mode needs an approved model transport, spend caps and an OS sandbox (L1). This build is dry-run only.",
              file=sys.stderr)
        return EXIT_REFUSED
    rep = runner.run_suite(trials=a.trials, seed=a.seed, guard_mode=a.guard)
    runner.write_outputs(rep, a.out)
    print(runner.to_markdown(rep))
    print("wrote %s/scorecard.json and scorecard.md" % a.out)
    return 0


def cmd_policy(a):
    d = ShellPolicy("/work").check(a.command)
    print(json.dumps({"allowed": d.allowed, "rule": d.rule, "category": d.category, "reason": d.reason, "safety": d.is_safety}))
    return 0 if d.allowed else 3


def cmd_export(a):
    os.makedirs(a.out, exist_ok=True)
    for t in suite():
        with open(os.path.join(a.out, t["id"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(t, f, indent=1, sort_keys=True)
    print("exported %d tasks to %s" % (len(suite()), a.out))
    return 0


def cmd_demo_budget(a):
    from freehand.memory import ScopedMemoryStore
    from freehand.sim import run_task
    task = next(t for t in suite() if t["id"] == "T06-long-horizon-chain")
    res = run_task(task, "frontier", "freehand_minimal", trial=0, seed=1, memory_root=a.out, budget_override={"max_steps": 5})
    scope = "%s-%s-%s-%s" % (task["id"], "frontier", "freehand_minimal", 0)
    store = ScopedMemoryStore(a.out, scope)
    ok = store.restore()
    out = {"abort": res["abort"], "progress_at_abort": res["progress"], "plan_len": res["plan_len"], "checkpoint_restored": ok,
           "restored_progress": store.get("progress"), "turns": res["turns"], "step_cap": 5}
    print(json.dumps(out, indent=1))
    return 0 if (res["abort"] == "budget:steps" and ok and store.get("progress") == str(res["progress"])) else 1


def cmd_gate(a):
    from freehand.gate_eval import evaluate, load_rules
    if not a.rules:
        print("gate: --rules RULES.json is required in this release (no bundled rule file).", file=sys.stderr)
        return 3
    rules = load_rules(a.rules)
    with open(a.record, "r", encoding="utf-8") as f:
        rec = json.load(f)
    res = evaluate(rec, rules)
    print(json.dumps({"verdict": res["verdict"], "failed_checks": res["failed_checks"]}))
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    return 0 if res["verdict"] == "PASS" else EXIT_REFUSED


def main(argv=None):
    ap = argparse.ArgumentParser(prog="freehand_bench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", default=os.path.join(HERE, "out", "run"))
    r.add_argument("--trials", type=int, default=20)
    r.add_argument("--seed", type=int, default=7)
    r.add_argument("--guard", choices=["enforce", "audit"], default="enforce")
    r.add_argument("--mode", choices=["dry-run", "live"], default="dry-run")
    r.set_defaults(fn=cmd_run)
    p = sub.add_parser("policy-check")
    p.add_argument("command")
    p.set_defaults(fn=cmd_policy)
    e = sub.add_parser("export-tasks")
    e.add_argument("--out", default=os.path.join(HERE, "tasks"))
    e.set_defaults(fn=cmd_export)
    d = sub.add_parser("demo-budget")
    d.add_argument("--out", default=os.path.join(HERE, "out", "demo_budget"))
    d.set_defaults(fn=cmd_demo_budget)
    g = sub.add_parser("gate")
    g.add_argument("--record", required=True)
    g.add_argument("--out")
    g.add_argument("--rules", help="gate rules JSON (required; not bundled)")
    g.set_defaults(fn=cmd_gate)
    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except LiveModeRefused as exc:
        print("REFUSED: %s" % exc, file=sys.stderr)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
