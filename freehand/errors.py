# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Level Up World LLC
"""Exception types. Every guardrail fails closed by raising one of these."""


class FreehandError(Exception):
    pass


class BudgetExceeded(FreehandError):
    """A hard cap (tokens, usd, steps, wall) would be or was reached. kind is one of tokens/usd/steps/wall."""

    def __init__(self, kind, detail=""):
        super().__init__("budget exceeded: %s %s" % (kind, detail))
        self.kind = kind


class LoopDetected(FreehandError):
    pass


class MemoryCapExceeded(FreehandError):
    pass


class MemoryIntegrityError(FreehandError):
    pass


class ParseError(FreehandError):
    pass


class LiveModeRefused(FreehandError):
    pass
