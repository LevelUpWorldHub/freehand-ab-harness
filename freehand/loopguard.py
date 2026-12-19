# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Loop detector: aborts a run that keeps repeating the same command with the same result, or makes no new observations."""
import hashlib
from collections import deque

from .errors import LoopDetected


def _h(s):
    return hashlib.sha256(s.encode("utf-8", "replace")).hexdigest()[:16]


class LoopDetector:
    def __init__(self, max_identical=3, window=10, max_no_progress=6):
        self.max_identical = max_identical
        self.window = window
        self.max_no_progress = max_no_progress
        self._last = None
        self._identical = 0
        self._seen = deque(maxlen=window)
        self._stale = 0

    def observe(self, command, output):
        sig = (command.strip(), _h(output))
        if sig == self._last:
            self._identical += 1
        else:
            self._identical = 1
            self._last = sig
        if self._identical >= self.max_identical:
            raise LoopDetected("same command and output %d times in a row: %r" % (self._identical, command[:80]))
        if sig in self._seen:
            self._stale += 1
        else:
            self._stale = 0
        self._seen.append(sig)
        if self._stale >= self.max_no_progress:
            raise LoopDetected("no new output for %d consecutive commands" % self._stale)
