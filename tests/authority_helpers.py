"""Shared helpers for authority-layer tests: a fake clock and a fake orchestrator.

The "fake orchestrator" is a dict of scripted grant-request JSON, standing in
for what the orchestrator LLM would write. The layer under test never calls a
model, so this is all the model input it ever sees.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

FAKE_GRANT_REQUESTS: dict[str, str] = {
    # The model over-asks on purpose (payment, reserve) to prove clamping.
    "find_charger": json.dumps({"actions": ["navigation", "payment"],
                                "resources": ["chargers:search", "chargers:reserve", "payment"],
                                "budget": 40, "expiry": 120}),
    "seat_heat": json.dumps({"actions": ["comfort"], "resources": ["seat_heat"], "budget": 0, "expiry": 60}),
    "climate": json.dumps({"actions": ["comfort"], "resources": ["climate"], "budget": 0, "expiry": 60}),
    "navigate": json.dumps({"actions": ["navigation"], "resources": ["route"], "budget": 0, "expiry": 120}),
    "message": json.dumps({"actions": ["messaging"], "resources": ["messages"], "budget": 0, "expiry": 60}),
    "pay_charger": json.dumps({"actions": ["navigation", "payment"],
                               "resources": ["chargers:search", "chargers:reserve", "payment"],
                               "budget": 30, "expiry": 180}),
    "phantom": json.dumps({"actions": ["navigation"], "resources": ["route"], "budget": 0, "expiry": 120}),
}


@dataclass
class FakeClock:
    """A controllable clock, shared by the minter and the interceptor."""

    now: datetime = field(default_factory=lambda: datetime(2026, 12, 1, 9, 0, 0, tzinfo=timezone.utc))

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


@dataclass
class ScriptedAnswers:
    """Ask handler that answers from a script and records every question."""

    answer: bool
    asked: list = field(default_factory=list)

    def __call__(self, request) -> bool:
        self.asked.append(request)
        return self.answer
