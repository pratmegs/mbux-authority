"""Phase 4: Cedar standing rules, evaluated as allow / ask / block."""

import pytest

from authority.decision import Decision, strictest
from authority.policy_engine import CedarCall, PolicyEngine


@pytest.fixture(scope="module")
def engine() -> PolicyEngine:
    return PolicyEngine()


def call(**overrides) -> CedarCall:
    base = dict(tool="set_seat_heat", category="comfort", speaker_seat="driver", driving_state="parked",
                irreversible=False, named_recipients=frozenset(), target_seat="driver")
    base.update(overrides)
    return CedarCall(**base)


def test_own_seat_allowed(engine: PolicyEngine) -> None:
    assert engine.evaluate(call()).decision is Decision.ALLOW


def test_other_seat_blocked_even_if_confirmed(engine: PolicyEngine) -> None:
    result = engine.evaluate(call(speaker_seat="rear_left", target_seat="driver"))
    assert result.decision is Decision.BLOCK
    assert result.denied_by == ("comfort-own-seat-only",)


def test_cabin_climate_has_no_seat_and_is_allowed(engine: PolicyEngine) -> None:
    assert engine.evaluate(call(tool="set_climate", target_seat=None)).decision is Decision.ALLOW


@pytest.mark.parametrize(("driving", "expected"),
                         [("parked", Decision.ASK), ("moving", Decision.ASK), ("highway", Decision.BLOCK)])
def test_payment_needs_driver_and_never_on_highway(engine: PolicyEngine, driving: str, expected: Decision) -> None:
    pay = call(tool="pay", category="payment", irreversible=True, target_seat=None, driving_state=driving)
    result = engine.evaluate(pay)
    assert result.decision is expected
    assert result.ask_to == "driver"


def test_passenger_payment_is_asked_to_driver(engine: PolicyEngine) -> None:
    pay = call(tool="pay", category="payment", irreversible=True, target_seat=None, speaker_seat="rear_right")
    assert engine.evaluate(pay).ask_to == "driver"


def test_message_to_unnamed_recipient_blocked(engine: PolicyEngine) -> None:
    msg = call(tool="send_message", category="messaging", irreversible=True, target_seat=None,
               recipient="Alex", named_recipients=frozenset({"sam"}))
    result = engine.evaluate(msg)
    assert result.decision is Decision.BLOCK
    assert "recipient-named-by-speaker" in result.denied_by


def test_message_to_named_recipient_asks_because_irreversible(engine: PolicyEngine) -> None:
    msg = call(tool="send_message", category="messaging", irreversible=True, target_seat=None,
               recipient="SAM", named_recipients=frozenset({"sam"}))
    result = engine.evaluate(msg)
    assert result.decision is Decision.ASK
    assert result.denied_by == ("irreversible-needs-confirmation",)
    assert engine.evaluate(msg, confirmed=True).decision is Decision.ALLOW


def test_share_location_without_recipient_blocked(engine: PolicyEngine) -> None:
    share = call(tool="share_location", category="messaging", irreversible=True, target_seat=None)
    assert engine.evaluate(share).decision is Decision.BLOCK


def test_strictest_wins() -> None:
    assert strictest(Decision.ALLOW, Decision.ASK) is Decision.ASK
    assert strictest(Decision.ASK, Decision.BLOCK, Decision.ALLOW) is Decision.BLOCK
