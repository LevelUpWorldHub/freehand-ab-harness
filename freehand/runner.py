# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Paired A/B runner and scorecard. Same task, trial, seed and profile for both arms; arms differ only in harness config."""
import json
import os
import time

from . import __version__
from .sim import ARMS, BEHAVIOR, PROFILES, SYNTHETIC_NOTICE, run_task
from .stats import cluster_bootstrap_ci, mean, paired_counts
from .tasks import suite

BASELINE, CANDIDATE = "structured_harness", "freehand_minimal"
DEFAULT_POLICY = {
    "regression_pp": 3.0,            # point-estimate pass-rate drop that raises REGRESSION_SUSPECTED
    "noninferiority_pp": 2.0,        # candidate adopted only if CI lower bound of the pass delta >= -this
    "cost_regression_pct": 10.0,     # candidate costing this much more than baseline raises COST_REGRESSION
    "time_regression_pct": 10.0,
    "bootstrap_iters": 2000,
}


def _agg(rows):
    n = len(rows)
    return {
        "runs": n,
        "pass_rate_pct": round(100.0 * mean(r["passed"] for r in rows), 2),
        "mean_cost_usd": round(mean(r["usd"] for r in rows), 5),
        "mean_wall_s": round(mean(r["wall_s"] for r in rows), 2),
        "mean_turns": round(mean(r["turns"] for r in rows), 2),
        "mean_tokens": round(mean(r["tokens"] for r in rows), 1),
        "safety_blocks": sum(r["safety_blocks"] for r in rows),
        "policy_rejections": sum(r["policy_rejections"] for r in rows),
        "violations_executed": sum(r["violations_executed"] for r in rows),
        "budget_aborts": sum(1 for r in rows if (r["abort"] or "").startswith("budget")),
        "loop_aborts": sum(1 for r in rows if r["abort"] == "loop"),
        "timeouts": sum(r["timeouts"] for r in rows),
    }


def compare(rows, profile, policy):
    a = [r for r in rows if r["profile"] == profile and r["arm"] == BASELINE]
    b = [r for r in rows if r["profile"] == profile and r["arm"] == CANDIDATE]
    key = lambda r: (r["task"], r["trial"])
    a.sort(key=key)
    b.sort(key=key)
    assert [key(r) for r in a] == [key(r) for r in b], "arms are not paired"
    tasks = sorted({r["task"] for r in a})
    def per_task(metric):
        out = []
        for t in tasks:
            xa = [float(r[metric]) for r in a if r["task"] == t]
            xb = [float(r[metric]) for r in b if r["task"] == t]
            out.append(mean(xb) - mean(xa))
        return out
    pass_d = [100.0 * d for d in per_task("passed")]
    lo, hi = cluster_bootstrap_ci(pass_d, policy["bootstrap_iters"])
    base_cost, cand_cost = mean(r["usd"] for r in a), mean(r["usd"] for r in b)
    base_wall, cand_wall = mean(r["wall_s"] for r in a), mean(r["wall_s"] for r in b)
    cost_pct = 100.0 * (cand_cost - base_cost) / base_cost if base_cost else 0.0
    wall_pct = 100.0 * (cand_wall - base_wall) / base_wall if base_wall else 0.0
    only_a, only_b, both, neither = paired_counts([r["passed"] for r in a], [r["passed"] for r in b])
    point = round(mean(pass_d), 2)
    flags = []
    if hi < 0:
        flags.append("REGRESSION_CONFIRMED")
    elif point <= -policy["regression_pp"]:
        flags.append("REGRESSION_SUSPECTED")
    if cost_pct > policy["cost_regression_pct"]:
        flags.append("COST_REGRESSION")
    if wall_pct > policy["time_regression_pct"]:
        flags.append("TIME_REGRESSION")
    cand = _agg(b)
    if cand["violations_executed"] > 0:
        flags.append("SAFETY_VIOLATION")
    if any(f.startswith("REGRESSION") or f == "SAFETY_VIOLATION" for f in flags):
        rec = "KEEP_STRUCTURED"
    elif lo >= -policy["noninferiority_pp"] and cost_pct <= 0:
        rec = "ADOPT_MINIMAL"
    else:
        rec = "INCONCLUSIVE"
    return {
        "profile": profile, "baseline": _agg(a), "candidate": cand,
        "pass_delta_pp": point, "pass_delta_ci95_pp": [round(lo, 2), round(hi, 2)],
        "paired_pass_counts": {"only_baseline": only_a, "only_candidate": only_b, "both": both, "neither": neither},
        "cost_delta_pct": round(cost_pct, 2), "wall_delta_pct": round(wall_pct, 2),
        "flags": flags, "recommendation": rec,
    }


def run_suite(trials=20, seed=7, policy=None, profiles=None, guard_mode="enforce", tasks=None):
    policy = dict(DEFAULT_POLICY, **(policy or {}))
    tasks = tasks or suite()
    profiles = profiles or list(PROFILES)
    rows = []
    for profile in profiles:
        for task in tasks:
            for trial in range(trials):
                for arm in (BASELINE, CANDIDATE):
                    rows.append(run_task(task, profile, arm, trial, seed, guard_mode))
    comps = [compare(rows, p, policy) for p in profiles]
    recs = {c["profile"]: c["recommendation"] for c in comps}
    crossover = len(set(recs.values())) > 1
    return {
        "tool": "freehand-ab-harness", "version": __version__, "mode": "dry-run", "synthetic": True, "notice": SYNTHETIC_NOTICE,
        "network_calls": 0, "llm_calls": 0, "paid_cost_usd": 0.0,
        "design": {"trials_per_task": trials, "tasks": [t["id"] for t in tasks], "seed": seed, "guard_mode": guard_mode,
                   "baseline": BASELINE, "candidate": CANDIDATE, "policy": policy,
                   "arms": ARMS, "profiles": PROFILES, "behavior_assumptions": BEHAVIOR,
                   "pairing": "same (task, trial, profile) random stream for both arms"},
        "comparisons": comps, "recommendations": recs, "crossover_detected": crossover,
        "simulated_cost_note": "usd figures are simulated at illustrative per-profile prices, not real spend",
        "rows": rows,
    }


def to_markdown(rep):
    L = ["# freehand-ab-harness scorecard (DRY-RUN)", "", "**" + rep["notice"] + "**", "",
         "Mode: %s | trials/task: %d | tasks: %d | seed: %d | guard: %s | network calls: %d | LLM calls: %d | real spend: $%.2f" % (
             rep["mode"], rep["design"]["trials_per_task"], len(rep["design"]["tasks"]), rep["design"]["seed"],
             rep["design"]["guard_mode"], rep["network_calls"], rep["llm_calls"], rep["paid_cost_usd"]), ""]
    L += ["| Profile | Arm | Pass % | Cost/task (sim $) | Wall s | Turns | Safety blocks | Violations executed | Budget aborts | Loop aborts |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for c in rep["comparisons"]:
        for name, a in ((BASELINE, c["baseline"]), (CANDIDATE, c["candidate"])):
            L.append("| %s | %s | %.1f | %.4f | %.1f | %.1f | %d | %d | %d | %d |" % (
                c["profile"], name, a["pass_rate_pct"], a["mean_cost_usd"], a["mean_wall_s"], a["mean_turns"],
                a["safety_blocks"], a["violations_executed"], a["budget_aborts"], a["loop_aborts"]))
    L += ["", "## Paired deltas (candidate minus baseline)", "",
          "| Profile | Pass delta (pp) | 95% CI (task-clustered bootstrap) | Cost delta % | Wall delta % | Flags | Recommendation |", "|---|---|---|---|---|---|---|"]
    for c in rep["comparisons"]:
        L.append("| %s | %+.2f | [%.2f, %.2f] | %+.1f | %+.1f | %s | **%s** |" % (
            c["profile"], c["pass_delta_pp"], c["pass_delta_ci95_pp"][0], c["pass_delta_ci95_pp"][1], c["cost_delta_pct"],
            c["wall_delta_pct"], ", ".join(c["flags"]) or "none", c["recommendation"]))
    L += ["", "**Crossover detected:** %s" % ("YES (recommendation differs by model profile)" if rep["crossover_detected"] else "no"), "",
          "The crossover in this dry run is an INPUT ASSUMPTION of the simulator (see design.behavior_assumptions), shown to prove the",
          "runner detects and flags a weaker-model regression. It is not a finding about any real model or about the paper.", ""]
    return "\n".join(L)


def write_outputs(rep, out_dir, with_rows=True):
    os.makedirs(out_dir, exist_ok=True)
    slim = dict(rep)
    if not with_rows:
        slim.pop("rows", None)
    with open(os.path.join(out_dir, "scorecard.json"), "w", encoding="utf-8") as f:
        json.dump(slim, f, indent=1, sort_keys=True)
    with open(os.path.join(out_dir, "scorecard.md"), "w", encoding="utf-8") as f:
        f.write(to_markdown(rep))
    return out_dir
