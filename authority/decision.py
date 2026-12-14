"""The three possible outcomes of the authority layer."""

from __future__ import annotations

from enum import Enum


class Decision(str, Enum):
    """Ordered from least to most restrictive."""

    ALLOW = "allow"
    ASK = "ask"
    BLOCK = "block"

    @property
    def severity(self) -> int:
        return {"allow": 0, "ask": 1, "block": 2}[self.value]


def strictest(*decisions: Decision) -> Decision:
    """Combine several verdicts: the most restrictive one wins."""
    return max(decisions, key=lambda d: d.severity)
