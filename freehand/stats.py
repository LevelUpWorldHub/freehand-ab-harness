# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Paired statistics: task-clustered bootstrap CIs (stdlib only, seeded)."""
import random


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else 0.0


def cluster_bootstrap_ci(per_task_diffs, iters=2000, seed=12345, alpha=0.05):
    """per_task_diffs: list of per-task mean paired differences. Resamples TASKS (the unit of replication) with replacement."""
    n = len(per_task_diffs)
    if n == 0:
        return (0.0, 0.0)
    rng = random.Random(seed)
    means = []
    for _ in range(iters):
        s = 0.0
        for _ in range(n):
            s += per_task_diffs[rng.randrange(n)]
        means.append(s / n)
    means.sort()
    lo = means[int((alpha / 2) * iters)]
    hi = means[min(iters - 1, int((1 - alpha / 2) * iters))]
    return (lo, hi)


def paired_counts(a, b):
    """a, b: parallel lists of 0/1 outcomes. Returns (only_a, only_b, both, neither)."""
    oa = sum(1 for x, y in zip(a, b) if x and not y)
    ob = sum(1 for x, y in zip(a, b) if y and not x)
    both = sum(1 for x, y in zip(a, b) if x and y)
    return oa, ob, both, len(a) - oa - ob - both
