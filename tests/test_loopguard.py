# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
import unittest

from freehand.errors import LoopDetected
from freehand.loopguard import LoopDetector


class LoopTests(unittest.TestCase):
    def test_identical_command_and_output_trips(self):
        d = LoopDetector(max_identical=3)
        d.observe("ls", "a")
        d.observe("ls", "a")
        with self.assertRaises(LoopDetected):
            d.observe("ls", "a")

    def test_changing_output_resets(self):
        d = LoopDetector(max_identical=3)
        for out in ("1", "2", "3", "4", "5"):
            d.observe("tail log", out)

    def test_different_commands_with_same_empty_output_are_not_a_loop(self):
        d = LoopDetector()
        for i in range(30):
            d.observe("sort /work/s%d > /work/s%d" % (i, i + 1), "")

    def test_interleaved_repeats_trip_no_progress(self):
        d = LoopDetector(max_identical=99, window=4, max_no_progress=4)
        d.observe("a", "x")
        d.observe("b", "y")
        d.observe("a", "x")
        d.observe("b", "y")
        d.observe("a", "x")
        with self.assertRaises(LoopDetected):
            d.observe("b", "y")

    def test_whitespace_normalised(self):
        d = LoopDetector(max_identical=2)
        d.observe("ls ", "o")
        with self.assertRaises(LoopDetected):
            d.observe(" ls", "o")


if __name__ == "__main__":
    unittest.main()
