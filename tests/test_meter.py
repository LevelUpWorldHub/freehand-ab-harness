# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import random
import unittest

from freehand.clock import VirtualClock
from freehand.errors import BudgetExceeded
from freehand.meter import Budget, UsageMeter


def meter(**kw):
    b = dict(max_tokens=1000, max_usd=1.0, max_steps=3, max_wall_s=100.0)
    b.update({k: v for k, v in kw.items() if k in b})
    return UsageMeter(Budget(**b), VirtualClock(), kw.get("pi", 0.0), kw.get("po", 0.0), kw.get("mo", 1024))


class MeterTests(unittest.TestCase):
    def test_step_cap(self):
        m = meter()
        for _ in range(3):
            m.reserve_turn(10, 10)
            m.charge_turn(10, 10, 1)
        with self.assertRaises(BudgetExceeded) as c:
            m.reserve_turn(10, 10)
        self.assertEqual(c.exception.kind, "steps")
        self.assertEqual(m.steps, 3)

    def test_token_cap_is_preflight_and_charges_nothing(self):
        m = meter()
        with self.assertRaises(BudgetExceeded) as c:
            m.reserve_turn(950, 100)
        self.assertEqual(c.exception.kind, "tokens")
        self.assertEqual((m.tokens, m.steps, m.usd), (0, 0, 0.0))

    def test_usd_cap(self):
        m = meter(max_usd=0.5, pi=1000.0, po=1000.0)  # $0.001 per token
        with self.assertRaises(BudgetExceeded) as c:
            m.reserve_turn(400, 200)
        self.assertEqual(c.exception.kind, "usd")
        m.reserve_turn(300, 150)
        m.charge_turn(300, 150, 1)
        self.assertAlmostEqual(m.usd, 0.45)

    def test_wall_cap_clamps_and_raises(self):
        m = meter(max_wall_s=100.0)
        m.reserve_turn(10, 10)
        with self.assertRaises(BudgetExceeded) as c:
            m.charge_turn(10, 10, 150.0)
        self.assertEqual(c.exception.kind, "wall")
        self.assertLessEqual(m.elapsed, 100.0)
        with self.assertRaises(BudgetExceeded):
            m.reserve_turn(1, 1)

    def test_clamp_timeout_and_charge_time(self):
        m = meter(max_wall_s=100.0)
        m.charge_time(40)
        self.assertEqual(m.clamp_timeout(500), 60)
        self.assertEqual(m.clamp_timeout(10), 10)
        m.charge_time(1000)
        self.assertEqual(m.elapsed, 100.0)
        with self.assertRaises(BudgetExceeded):
            m.clamp_timeout(1)

    def test_charge_requires_reservation_and_clips_output(self):
        m = meter()
        with self.assertRaises(RuntimeError):
            m.charge_turn(1, 1, 0)
        m.reserve_turn(10, 20)
        m.charge_turn(10, 500, 0)  # model tried to emit more than it reserved
        self.assertEqual(m.tokens_out, 20)
        m.reserve_turn(10, 20)
        with self.assertRaises(ValueError):
            m.charge_turn(11, 1, 0)

    def test_max_output_tokens_clamp_on_reserve(self):
        m = meter(mo=50)
        self.assertEqual(m.reserve_turn(10, 500), 50)

    def test_invariant_never_exceeds_caps_under_random_load(self):
        rng = random.Random(99)
        for trial in range(200):
            m = meter(max_tokens=rng.randint(200, 5000), max_usd=rng.uniform(0.01, 0.5), max_steps=rng.randint(2, 30),
                      max_wall_s=rng.uniform(5, 200), pi=rng.uniform(1, 100), po=rng.uniform(1, 200), mo=rng.choice([64, 256, 1024]))
            for _ in range(100):
                try:
                    tin, tout = rng.randint(1, 800), rng.randint(1, 900)
                    m.reserve_turn(tin, tout)
                    m.charge_turn(tin, tout, rng.uniform(0, 50))
                    m.charge_time(rng.uniform(0, 30))
                except BudgetExceeded:
                    pass
                self.assertLessEqual(m.tokens, m.budget.max_tokens)
                self.assertLessEqual(m.usd, m.budget.max_usd + 1e-9)
                self.assertLessEqual(m.steps, m.budget.max_steps)
                self.assertLessEqual(m.elapsed, m.budget.max_wall_s + 1e-9)

    def test_footer_and_snapshot(self):
        m = meter(pi=1.0, po=1.0)
        m.reserve_turn(200, 100)
        m.charge_turn(200, 100, 2)
        f = m.footer(ctx_tokens=2500)
        for part in ("[turn 1", "ctx 2.5K", "tokens 0.3K", "left:", "steps]"):
            self.assertIn(part, f)
        s = m.snapshot()
        self.assertEqual((s["tokens_in"], s["tokens_out"], s["steps"]), (200, 100, 1))

    def test_budget_validation(self):
        for kw in ({"max_tokens": 0}, {"max_usd": 0}, {"max_steps": -1}, {"max_wall_s": 0}):
            with self.assertRaises(ValueError):
                UsageMeter(Budget(**kw), VirtualClock())


if __name__ == "__main__":
    unittest.main()
