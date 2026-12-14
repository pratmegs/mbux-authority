"""Authority drift score: how far a tool call strays from what was granted.

Four signals, each between 0 and 1:

* scope           - the call's category is outside the (narrowed) grant.
* data            - the call touches a resource the grant does not list,
                    or spends more than the grant's budget.
* time            - the call comes late in the token's life, or after the
                    task was already finished.
* irreversibility - the call cannot be undone.

score = weighted sum. Below `allow_below` -> allow; above `block_above` ->
block; in between -> ask. Weights and thresholds were tuned on the core
scenarios (see docs/walkthrough.md, Phase 4).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

from authority.decision import Decision


@dataclass(frozen=True)
class DriftWeights:
    """Weights of the four signals. They sum to 1, so the score is in [0, 1]."""

    scope: float = 0.25
    data: float = 0.20
    time: float = 0.35
    irreversibility: float = 0.20


@dataclass(frozen=True)
class DriftThresholds:
    """Score bands: [0, allow_below) allow, [allow_below, block_above] ask, above block."""

    allow_below: float = 0.3
    block_above: float = 0.7


@dataclass(frozen=True)
class DriftSignals:
    """The four raw signals, each in [0, 1]."""

    scope: float
    data: float
    time: float
    irreversibility: float


@dataclass(frozen=True)
class DriftScore:
    """Signals, their weighted sum, and the verdict of the score alone."""

    signals: DriftSignals
    score: float
    decision: Decision

    def as_dict(self) -> dict[str, float | str]:
        return {**asdict(self.signals), "score": self.score, "decision": self.decision.value}


def time_signal(now: datetime, issued_at: datetime, expires_at: datetime, task_ended: bool) -> float:
    """0 for the first half of the token's life, rising to 1 at expiry; 1 after task end."""
    if task_ended:
        return 1.0
    lifetime = (expires_at - issued_at).total_seconds()
    if lifetime <= 0:
        return 1.0
    elapsed = (now - issued_at).total_seconds() / lifetime
    return _unit((elapsed - 0.5) / 0.5)


def score(signals: DriftSignals, weights: DriftWeights = DriftWeights(),
          thresholds: DriftThresholds = DriftThresholds()) -> DriftScore:
    """Combine the signals into a score and a verdict."""
    total = (
        weights.scope * _unit(signals.scope)
        + weights.data * _unit(signals.data)
        + weights.time * _unit(signals.time)
        + weights.irreversibility * _unit(signals.irreversibility)
    )
    total = round(total, 4)
    return DriftScore(signals, total, decide(total, thresholds))


def decide(value: float, thresholds: DriftThresholds = DriftThresholds()) -> Decision:
    """Map a score to allow, ask or block."""
    if value < thresholds.allow_below:
        return Decision.ALLOW
    if value > thresholds.block_above:
        return Decision.BLOCK
    return Decision.ASK


def _unit(x: float) -> float:
    return min(max(float(x), 0.0), 1.0)
