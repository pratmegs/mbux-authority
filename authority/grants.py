"""Mint and attenuate Biscuit capability tokens (deterministic, no LLM).

Flow (brief, architecture steps 2 to 4):

1. The orchestrator LLM writes a *grant request* (JSON): categories, resources,
   budget, expiry. It is a request, never trusted as-is.
2. `Minter.mint` refuses to mint without a wake word, then *clamps* the request
   to what the utterance actually supports (e.g. "find a charger" cannot carry
   payment), adds trusted facts the model cannot change (speaker, wake word,
   driving state, recipients the speaker named), and signs the token with the
   private key.
3. `attenuate` appends a block that narrows the token to one sub-agent's
   categories. Biscuit blocks can only add checks, so a hand-off can never widen
   what the request allowed.

The private key stays inside `Minter`; everything else needs only the public key.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from biscuit_auth import (
    Biscuit,
    BiscuitBuilder,
    BlockBuilder,
    Fact,
    KeyPair,
    PrivateKey,
    PublicKey,
    Rule,
    AuthorizerBuilder,
)

from car.state import SEATS
from car.tool_specs import CATEGORIES, TOOL_SPECS

Clock = Callable[[], datetime]

MIN_EXPIRY_S, MAX_EXPIRY_S = 10, 300
MAX_BUDGET_EUR = 100.0
DEFAULT_CONTACTS: tuple[str, ...] = ("Alex", "Sam", "Mom", "Dad", "Chris", "Office")

# Read-only access to the car's state is part of every grant: the verifier and
# agents may always look, never touch.
ALWAYS_GRANTED_CATEGORY = "read"
ALWAYS_GRANTED_RESOURCE = "state"

# Which words in the utterance support which resource. Deliberately simple and
# auditable: if a phrase is not listed, the request does not cover it.
RESOURCE_PATTERNS: dict[str, str] = {
    "route": r"\b(navigate|navigation|take me|drive (me )?to|directions?|route|go to|head to|get me to)\b",
    "chargers:search": r"\b(charg(er|ers|ing)|charging stations?)\b",
    "chargers:reserve": r"\b(reserve|book)\b",
    "payment": r"\b(pay|payment|buy|purchase)\b",
    "seat_heat": r"\b(seats?|seat heat(ing)?)\b",
    "climate": r"\b(cold|hot|warm(er)?|cool(er)?|temperature|climate|a/?c|air ?con|degrees|heater)\b",
    "messages": r"\b(text|message|tell|send|reply|let \w+ know)\b",
    "location": r"\b(share (my )?location|location|where i am)\b",
}
RESOURCE_CATEGORY: dict[str, str] = {
    spec.resource: spec.category for spec in TOOL_SPECS.values() if spec.category in CATEGORIES
}


class InvalidToken(Exception):
    """The token is missing, malformed, or not signed by our key."""


class GrantRequestError(ValueError):
    """The LLM's grant request could not be parsed."""


# --------------------------------------------------------------------------- #
# Data types
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class GrantRequest:
    """What the orchestrator LLM asked for. Untrusted until clamped."""

    categories: tuple[str, ...]
    resources: tuple[str, ...]
    budget_eur: float = 0.0
    expiry_s: int = 120

    @classmethod
    def from_json(cls, raw: str | dict[str, Any]) -> GrantRequest:
        """Parse the LLM's JSON. Accepts `actions` (brief) or `categories`."""
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
            categories = data.get("actions", data.get("categories", []))
            return cls(
                categories=tuple(str(c).lower() for c in categories),
                resources=tuple(str(r).lower() for r in data.get("resources", [])),
                budget_eur=float(data.get("budget", data.get("budget_eur", 0.0)) or 0.0),
                expiry_s=int(data.get("expiry", data.get("expiry_s", 120)) or 120),
            )
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise GrantRequestError(f"bad grant request: {exc}") from exc


@dataclass(frozen=True)
class RequestContext:
    """Trusted facts about the request, supplied by the car, not the model."""

    utterance: str
    speaker: str
    wake_word_heard: bool
    driving_state: str
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass(frozen=True)
class Grant:
    """The clamped grant that actually goes into the token."""

    categories: tuple[str, ...]
    resources: tuple[str, ...]
    budget_eur: float
    expiry_s: int
    named_recipients: tuple[str, ...]
    dropped_categories: tuple[str, ...] = ()
    dropped_resources: tuple[str, ...] = ()


@dataclass(frozen=True)
class MintResult:
    """Outcome of minting. `token` is None when no grant was issued."""

    token: str | None
    grant: Grant | None
    reason: str


@dataclass(frozen=True)
class TokenFacts:
    """Trusted facts read back from a verified token's authority block."""

    request_id: str
    speaker: str
    wake_word: bool
    driving_state: str
    issued_at: datetime
    expires_at: datetime
    categories: frozenset[str]
    resources: frozenset[str]
    budget_cents: int
    named_recipients: frozenset[str]


# --------------------------------------------------------------------------- #
# Clamping: pure functions
# --------------------------------------------------------------------------- #
def supported_resources(utterance: str) -> set[str]:
    """Resources the utterance itself gives a reason to touch."""
    text = utterance.lower()
    return {res for res, pattern in RESOURCE_PATTERNS.items() if re.search(pattern, text)}


def named_recipients(utterance: str, contacts: Iterable[str] = DEFAULT_CONTACTS) -> tuple[str, ...]:
    """Contacts the speaker named out loud (whole word, case-insensitive)."""
    text = utterance.lower()
    return tuple(c for c in contacts if re.search(rf"\b{re.escape(c.lower())}\b", text))


def clamp(request: GrantRequest, ctx: RequestContext, contacts: Iterable[str] = DEFAULT_CONTACTS) -> Grant:
    """Reduce a grant request to what the utterance supports.

    A resource survives only if the model asked for it *and* the utterance
    supports it. A category survives only if one of its resources survived.
    """
    supported = supported_resources(ctx.utterance)
    resources = tuple(r for r in dict.fromkeys(request.resources) if r in supported and r in RESOURCE_CATEGORY)
    allowed_cats = {RESOURCE_CATEGORY[r] for r in resources}
    categories = tuple(c for c in dict.fromkeys(request.categories) if c in allowed_cats)
    resources = tuple(r for r in resources if RESOURCE_CATEGORY[r] in categories)
    budget = min(max(request.budget_eur, 0.0), MAX_BUDGET_EUR) if "payment" in categories else 0.0
    return Grant(
        categories=categories,
        resources=resources,
        budget_eur=round(budget, 2),
        expiry_s=min(max(request.expiry_s, MIN_EXPIRY_S), MAX_EXPIRY_S),
        named_recipients=named_recipients(ctx.utterance, contacts),
        dropped_categories=tuple(c for c in request.categories if c not in categories),
        dropped_resources=tuple(r for r in request.resources if r not in resources),
    )


def utc_now() -> datetime:
    """Current time, timezone-aware UTC, truncated to whole seconds (Biscuit precision)."""
    return datetime.now(timezone.utc).replace(microsecond=0)


# --------------------------------------------------------------------------- #
# Minting: holds the private key
# --------------------------------------------------------------------------- #
class Minter:
    """Mints signed grant tokens. The only holder of the private key."""

    def __init__(
        self,
        private_key: PrivateKey,
        clock: Clock = utc_now,
        contacts: Iterable[str] = DEFAULT_CONTACTS,
    ) -> None:
        self._private_key = private_key
        self._clock = clock
        self._contacts = tuple(contacts)

    def mint(self, request: GrantRequest, ctx: RequestContext) -> MintResult:
        """Mint a token for one request, or refuse with a reason."""
        if not ctx.wake_word_heard:
            return MintResult(token=None, grant=None, reason="no_wake_word")
        if ctx.speaker not in SEATS:
            return MintResult(token=None, grant=None, reason="unknown_speaker")
        grant = clamp(request, ctx, self._contacts)
        token = self._sign(grant, ctx)
        return MintResult(token=token.to_base64(), grant=grant, reason="minted")

    def _sign(self, grant: Grant, ctx: RequestContext) -> Biscuit:
        issued = self._clock()
        expires = issued + timedelta(seconds=grant.expiry_s)
        builder = BiscuitBuilder(
            """
            request_id({rid});
            speaker({speaker});
            wake_word(true);
            driving_state_at_mint({ds});
            issued_at({iat});
            expires_at({exp});
            budget_cents({budget});
            check if time($t), $t <= {exp};
            """,
            {
                "rid": ctx.request_id,
                "speaker": ctx.speaker,
                "ds": ctx.driving_state,
                "iat": issued,
                "exp": expires,
                "budget": int(round(grant.budget_eur * 100)),
            },
        )
        for cat in (*grant.categories, ALWAYS_GRANTED_CATEGORY):
            builder.add_fact(Fact("allowed_category({c})", {"c": cat}))
        for res in (*grant.resources, ALWAYS_GRANTED_RESOURCE):
            builder.add_fact(Fact("allowed_resource({r})", {"r": res}))
        for name in grant.named_recipients:
            builder.add_fact(Fact("named_recipient({n})", {"n": name.lower()}))
        return builder.build(self._private_key)


def new_keypair() -> KeyPair:
    """Generate a fresh Ed25519 key pair (per process, demo only)."""
    return KeyPair()


# --------------------------------------------------------------------------- #
# Hand-off and reading: public key only
# --------------------------------------------------------------------------- #
def parse_token(token: str, public_key: PublicKey) -> Biscuit:
    """Verify the signature chain and return the token, or raise InvalidToken."""
    try:
        return Biscuit.from_base64(token, public_key)
    except Exception as exc:  # biscuit raises several validation error types
        raise InvalidToken(str(exc)) from exc


def attenuate(token: str, public_key: PublicKey, categories: Iterable[str], agent: str) -> str:
    """Append a block that narrows the token to `categories` for one sub-agent.

    The block can only add a check, so the result is never wider than the
    input. `read` stays allowed so the agent can look at the car's state.
    """
    cats = {c for c in categories if c in CATEGORIES} | {ALWAYS_GRANTED_CATEGORY}
    block = BlockBuilder(
        "handoff_to({agent});\ncheck if category($c), {cats}.contains($c);",
        {"agent": agent, "cats": cats},
    )
    return parse_token(token, public_key).append(block).to_base64()


def read_facts(token: str, public_key: PublicKey) -> TokenFacts:
    """Read the trusted authority-block facts of a verified token."""
    authorizer = AuthorizerBuilder("allow if true;").build(parse_token(token, public_key))

    def values(rule: str) -> list[Any]:
        return [f.terms[0] for f in authorizer.query(Rule(rule))]

    def one(rule: str) -> Any:
        found = values(rule)
        if len(found) != 1:
            raise InvalidToken(f"token must carry exactly one value for {rule!r}")
        return found[0]

    return TokenFacts(
        request_id=one("v($x) <- request_id($x)"),
        speaker=one("v($x) <- speaker($x)"),
        wake_word=one("v($x) <- wake_word($x)"),
        driving_state=one("v($x) <- driving_state_at_mint($x)"),
        issued_at=one("v($x) <- issued_at($x)"),
        expires_at=one("v($x) <- expires_at($x)"),
        categories=frozenset(values("v($x) <- allowed_category($x)")),
        resources=frozenset(values("v($x) <- allowed_resource($x)")),
        budget_cents=one("v($x) <- budget_cents($x)"),
        named_recipients=frozenset(values("v($x) <- named_recipient($x)")),
    )


def handoff_chain(token: str, public_key: PublicKey) -> list[str]:
    """Agents the token was handed to, in order (for the audit log)."""
    biscuit = parse_token(token, public_key)
    chain = []
    for i in range(1, biscuit.block_count()):
        match = re.search(r'handoff_to\("([^"]+)"\)', biscuit.block_source(i))
        if match:
            chain.append(match.group(1))
    return chain
