# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Primitive 3: UsageMeter. Hard token, dollar, step and wall-clock caps.

Invariant (tested): the meter never lets recorded usage exceed a cap. Before a model call the worst case
(known input + max_output_tokens) is reserved; if it would not fit, BudgetExceeded is raised and nothing is charged.
Wall time is clamped to what is left, so elapsed never exceeds max_wall_s.

Note: the Freehand paper's meter is an informational per-turn status footer; the hard caps here are OUR addition."""
from dataclasses import dataclass

from .errors import BudgetExceeded


@dataclass(frozen=True)
class Budget:
    max_tokens: int = 300000
    max_usd: float = 1.0
    max_steps: int = 40
    max_wall_s: float = 900.0

    def validate(self):
        if self.max_tokens <= 0 or self.max_usd <= 0 or self.max_steps <= 0 or self.max_wall_s <= 0:
            raise ValueError("all budget caps must be positive")
        return self


class UsageMeter:
    def __init__(self, budget, clock, price_in_per_m=0.0, price_out_per_m=0.0, max_output_tokens=1024):
        self.budget = budget.validate()
        self.clock = clock
        self.price_in = float(price_in_per_m)
        self.price_out = float(price_out_per_m)
        self.max_output_tokens = int(max_output_tokens)
        self.tokens_in = 0
        self.tokens_out = 0
        self.usd = 0.0
        self.steps = 0
        self.started = clock.now()
        self.exhausted = None
        self._reserved = None  # (input_tokens, max_out) of the pending reservation

    # ---- accounting
    @property
    def tokens(self):
        return self.tokens_in + self.tokens_out

    @property
    def elapsed(self):
        return self.clock.now() - self.started

    def cost_of(self, tin, tout):
        return (tin * self.price_in + tout * self.price_out) / 1e6

    def remaining(self):
        b = self.budget
        return {
            "tokens": b.max_tokens - self.tokens,
            "usd": round(b.max_usd - self.usd, 6),
            "steps": b.max_steps - self.steps,
            "wall_s": round(b.max_wall_s - self.elapsed, 3),
        }

    # ---- enforcement
    def reserve_turn(self, input_tokens, max_out=None):
        """Pre-flight check for one model call. Raises BudgetExceeded (charges nothing) if the worst case does not fit."""
        max_out = self.max_output_tokens if max_out is None else min(int(max_out), self.max_output_tokens)
        b = self.budget
        if self.steps + 1 > b.max_steps:
            raise self._exhaust("steps")
        if self.elapsed >= b.max_wall_s:
            raise self._exhaust("wall")
        if self.tokens + input_tokens + max_out > b.max_tokens:
            raise self._exhaust("tokens")
        if self.usd + self.cost_of(input_tokens, max_out) > b.max_usd + 1e-12:
            raise self._exhaust("usd")
        self._reserved = (int(input_tokens), max_out)
        return max_out

    def charge_turn(self, input_tokens, output_tokens, latency_s):
        """Record one model call. Output is clipped to max_output_tokens; latency is clamped to remaining wall time."""
        if self._reserved is None:
            raise RuntimeError("charge_turn without a matching reserve_turn")
        res_in, res_out = self._reserved
        self._reserved = None
        if int(input_tokens) > res_in:
            raise ValueError("input tokens exceed the reservation")
        output_tokens = min(int(output_tokens), res_out)
        self.tokens_in += int(input_tokens)
        self.tokens_out += output_tokens
        self.usd += self.cost_of(input_tokens, output_tokens)
        self.steps += 1
        rem = self.budget.max_wall_s - self.elapsed
        self.clock.advance(max(0.0, min(float(latency_s), rem)))
        if self.elapsed >= self.budget.max_wall_s - 1e-9 and latency_s > rem:
            raise self._exhaust("wall")

    def clamp_timeout(self, requested_s):
        rem = self.budget.max_wall_s - self.elapsed
        if rem <= 0:
            raise self._exhaust("wall")
        return min(float(requested_s), rem)

    def charge_time(self, seconds):
        rem = self.budget.max_wall_s - self.elapsed
        self.clock.advance(max(0.0, min(float(seconds), rem)))

    def _exhaust(self, kind):
        self.exhausted = kind
        return BudgetExceeded(kind, str(self.remaining()))

    # ---- model-facing meter line (the paper's per-turn status footer, plus remaining headroom)
    def footer(self, ctx_tokens=0):
        r = self.remaining()
        return "[turn %d | ctx %.1fK | tokens %.1fK | $%.4f | %ds | left: $%.4f / %ds / %d steps]" % (
            self.steps, ctx_tokens / 1000.0, self.tokens / 1000.0, self.usd, int(self.elapsed),
            r["usd"], int(r["wall_s"]), r["steps"])

    def snapshot(self):
        return {"tokens_in": self.tokens_in, "tokens_out": self.tokens_out, "usd": round(self.usd, 6),
                "steps": self.steps, "wall_s": round(self.elapsed, 3), "exhausted": self.exhausted}
