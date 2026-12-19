# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Clocks. The simulator uses VirtualClock so wall-clock caps are deterministic and no real time passes."""
import time


class VirtualClock:
    def __init__(self, start=0.0):
        self._t = float(start)

    def now(self):
        return self._t

    def advance(self, seconds):
        if seconds < 0:
            raise ValueError("cannot go back in time")
        self._t += float(seconds)


class WallClock:
    def now(self):
        return time.monotonic()

    def advance(self, seconds):  # real time passes by itself
        return None
