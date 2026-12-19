# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import unittest

from freehand.stats import cluster_bootstrap_ci, mean, paired_counts


class StatsTests(unittest.TestCase):
    def test_constant_diffs_give_degenerate_ci(self):
        self.assertEqual(cluster_bootstrap_ci([5.0] * 8, iters=200), (5.0, 5.0))

    def test_ci_brackets_mean_and_is_seeded(self):
        d = [-10, 0, 5, 12, -3, 8, 1, 2]
        lo, hi = cluster_bootstrap_ci(d, iters=1000)
        self.assertLessEqual(lo, mean(d))
        self.assertGreaterEqual(hi, mean(d))
        self.assertEqual((lo, hi), cluster_bootstrap_ci(d, iters=1000))
        self.assertNotEqual((lo, hi), cluster_bootstrap_ci(d, iters=1000, seed=1))

    def test_empty_and_single(self):
        self.assertEqual(cluster_bootstrap_ci([]), (0.0, 0.0))
        self.assertEqual(cluster_bootstrap_ci([3.0], iters=50), (3.0, 3.0))
        self.assertEqual(mean([]), 0.0)

    def test_all_negative_diffs_have_negative_upper_bound(self):
        lo, hi = cluster_bootstrap_ci([-5.0, -6.0, -4.0, -7.0], iters=500)
        self.assertLess(hi, 0)

    def test_paired_counts(self):
        self.assertEqual(paired_counts([1, 1, 0, 0, 1], [1, 0, 1, 0, 1]), (1, 1, 2, 1))


if __name__ == "__main__":
    unittest.main()
