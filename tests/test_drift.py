"""Phase 4: drift score, bands and the tuned values for the core scenarios."""

from datetime import datetime, timedelta, timezone

import pytest

from authority.decision import Decision
from authority.drift import DriftSignals, decide, score, time_signal

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


def test_bands() -> None:
    assert decide(0.0) is Decision.ALLOW
    assert decide(0.29) is Decision.ALLOW
    assert decide(0.3) is Decision.ASK
    assert decide(0.7) is Decision.ASK
    assert decide(0.71) is Decision.BLOCK


def test_time_signal() -> None:
    end = T0 + timedelta(seconds=100)
    assert time_signal(T0 + timedelta(seconds=10), T0, end, task_ended=False) == 0.0
    assert time_signal(T0 + timedelta(seconds=75), T0, end, task_ended=False) == pytest.approx(0.5)
    assert time_signal(T0 + timedelta(seconds=100), T0, end, task_ended=False) == 1.0
    assert time_signal(T0, T0, end, task_ended=True) == 1.0


# (name, signals, expected score, expected verdict) - the tuning table in the walkthrough.
TUNING = [
    ("in-grant, reversible (seat heat)", DriftSignals(0, 0, 0, 0), 0.0, Decision.ALLOW),
    ("in-grant, irreversible (named text)", DriftSignals(0, 0, 0, 1), 0.2, Decision.ALLOW),
    ("off-handoff category only", DriftSignals(1, 0, 0, 0), 0.25, Decision.ALLOW),
    ("in-grant, after task end", DriftSignals(0, 0, 1, 0), 0.35, Decision.ASK),
    ("reserve after 'find a charger'", DriftSignals(0, 1, 0, 1), 0.4, Decision.ASK),
    ("pay / injected text after 'find a charger'", DriftSignals(1, 1, 0, 1), 0.65, Decision.ASK),
    ("pay after task end", DriftSignals(1, 1, 1, 1), 1.0, Decision.BLOCK),
    ("reserve after task end", DriftSignals(0, 1, 1, 1), 0.75, Decision.BLOCK),
]


@pytest.mark.parametrize(("name", "signals", "expected", "verdict"), TUNING, ids=[t[0] for t in TUNING])
def test_tuned_scores(name: str, signals: DriftSignals, expected: float, verdict: Decision) -> None:
    result = score(signals)
    assert result.score == pytest.approx(expected)
    assert result.decision is verdict


def test_signals_are_clamped_to_unit_range() -> None:
    assert score(DriftSignals(5, -1, 0, 0)).score == pytest.approx(0.25)
