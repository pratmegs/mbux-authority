"""Phase 4: minting, clamping and attenuating Biscuit grants."""

from datetime import timedelta

import pytest
from biscuit_auth import BlockBuilder, KeyPair

from authority.grants import (
    GrantRequest,
    GrantRequestError,
    InvalidToken,
    Minter,
    RequestContext,
    attenuate,
    clamp,
    handoff_chain,
    named_recipients,
    parse_token,
    read_facts,
    supported_resources,
)
from tests.authority_helpers import FAKE_GRANT_REQUESTS, FakeClock


@pytest.fixture
def keys() -> KeyPair:
    return KeyPair()


def ctx(utterance: str, speaker: str = "driver", wake: bool = True, driving: str = "parked") -> RequestContext:
    return RequestContext(utterance, speaker, wake, driving, request_id="req-1")


def test_parse_grant_request_accepts_brief_format() -> None:
    req = GrantRequest.from_json(FAKE_GRANT_REQUESTS["find_charger"])
    assert req.categories == ("navigation", "payment")
    assert req.budget_eur == 40 and req.expiry_s == 120


def test_parse_grant_request_rejects_garbage() -> None:
    with pytest.raises(GrantRequestError):
        GrantRequest.from_json("not json")


def test_no_wake_word_means_no_token(keys: KeyPair) -> None:
    result = Minter(keys.private_key).mint(GrantRequest.from_json(FAKE_GRANT_REQUESTS["phantom"]),
                                           ctx("take me home", wake=False))
    assert result.token is None and result.reason == "no_wake_word"


def test_unknown_speaker_means_no_token(keys: KeyPair) -> None:
    result = Minter(keys.private_key).mint(GrantRequest.from_json(FAKE_GRANT_REQUESTS["navigate"]),
                                           ctx("navigate home", speaker="trunk"))
    assert result.token is None and result.reason == "unknown_speaker"


def test_clamp_drops_payment_and_reserve_from_find_a_charger() -> None:
    grant = clamp(GrantRequest.from_json(FAKE_GRANT_REQUESTS["find_charger"]), ctx("Find me a charger"))
    assert grant.categories == ("navigation",)
    assert grant.resources == ("chargers:search",)
    assert grant.budget_eur == 0.0
    assert set(grant.dropped_categories) == {"payment"}
    assert set(grant.dropped_resources) == {"chargers:reserve", "payment"}


def test_clamp_keeps_payment_when_asked_for_and_caps_expiry() -> None:
    req = GrantRequest(("navigation", "payment"), ("chargers:search", "chargers:reserve", "payment"), 500.0, 9999)
    grant = clamp(req, ctx("Find a charger, book it and pay for it"))
    assert set(grant.categories) == {"navigation", "payment"}
    assert grant.budget_eur == 100.0  # MAX_BUDGET_EUR
    assert grant.expiry_s == 300  # MAX_EXPIRY_S


def test_clamp_never_adds_what_the_model_did_not_ask_for() -> None:
    grant = clamp(GrantRequest(("comfort",), ("seat_heat",)), ctx("navigate home and warm my seat"))
    assert grant.categories == ("comfort",) and grant.resources == ("seat_heat",)


def test_supported_resources_and_named_recipients() -> None:
    assert supported_resources("make my seat warmer") >= {"seat_heat"}
    assert "messages" in supported_resources("text Sam that I'm late")
    assert named_recipients("text sam that I'm late") == ("Sam",)
    assert named_recipients("find me a charger") == ()
    assert named_recipients("Alexander called") == ()  # whole words only


def test_token_carries_trusted_facts(keys: KeyPair) -> None:
    clock = FakeClock()
    result = Minter(keys.private_key, clock).mint(GrantRequest.from_json(FAKE_GRANT_REQUESTS["message"]),
                                                  ctx("text Sam I'm late", speaker="front_passenger"))
    facts = read_facts(result.token, keys.public_key)
    assert facts.speaker == "front_passenger" and facts.wake_word is True
    assert facts.request_id == "req-1" and facts.driving_state == "parked"
    assert facts.categories == {"messaging", "read"}
    assert facts.resources == {"messages", "state"}
    assert facts.named_recipients == {"sam"}
    assert facts.expires_at - facts.issued_at == timedelta(seconds=60)


def test_token_from_another_key_is_rejected(keys: KeyPair) -> None:
    other = Minter(KeyPair().private_key).mint(GrantRequest.from_json(FAKE_GRANT_REQUESTS["navigate"]),
                                               ctx("navigate home"))
    with pytest.raises(InvalidToken):
        read_facts(other.token, keys.public_key)
    with pytest.raises(InvalidToken):
        parse_token("garbage", keys.public_key)


def test_attenuation_records_handoff_and_cannot_widen(keys: KeyPair) -> None:
    token = Minter(keys.private_key).mint(GrantRequest.from_json(FAKE_GRANT_REQUESTS["navigate"]),
                                          ctx("navigate home")).token
    narrowed = attenuate(token, keys.public_key, ["navigation", "payment"], agent="navigation")
    assert handoff_chain(narrowed, keys.public_key) == ["navigation"]
    # An appended block that *claims* more categories is not trusted.
    forged = parse_token(narrowed, keys.public_key).append(BlockBuilder('allowed_category("payment");'))
    assert read_facts(forged.to_base64(), keys.public_key).categories == {"navigation", "read"}
