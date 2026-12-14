"""The interceptor: the only path from agents to car tools.

It wraps an MCP `ClientSession`. For every tool call it:

1. verifies the Biscuit token's signature (public key only) and expiry,
2. checks the call against every token block (what *this request* allowed),
3. evaluates the car's standing Cedar policies,
4. computes the drift score,
5. combines them: the strictest of the three verdicts wins,
6. on "ask", puts one yes-or-no question to the right person,
7. executes through MCP only if allowed,
8. verifies the car's real state against the expected change,
9. writes one audit row.

Every step is plain deterministic code. No LLM takes part in any decision.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from biscuit_auth import AuthorizationError, AuthorizerBuilder, PublicKey
from mcp.client.session import ClientSession

from authority.ask import AskHandler, AskRequest, deny_all, make_question
from authority.audit import AuditLog, AuditRecord
from authority.decision import Decision, strictest
from authority.drift import DriftScore, DriftSignals, DriftThresholds, DriftWeights, score, time_signal
from authority.grants import Clock, InvalidToken, TokenFacts, parse_token, read_facts, utc_now
from authority.policy_engine import CedarCall, CedarResult, PolicyEngine
from authority.verify import VerifyResult, verify
from car.tool_specs import TOOL_SPECS, ToolSpec, call_cost_eur


@dataclass(frozen=True)
class CallContext:
    """Per-call information from the agent graph (code, not the model)."""

    agent: str = "unknown"
    task_ended: bool = False


@dataclass(frozen=True)
class Evaluation:
    """Everything the layer concluded about one call, before executing it."""

    decision: Decision
    reasons: tuple[str, ...]
    in_grant: bool | None = None
    drift: DriftScore | None = None
    cedar: CedarResult | None = None
    facts: TokenFacts | None = None


@dataclass(frozen=True)
class InterceptResult:
    """What happened to one tool call, end to end."""

    tool: str
    args: dict[str, Any]
    evaluation: Evaluation
    outcome: str  # executed | blocked | declined
    ask: AskRequest | None = None
    answer: bool | None = None
    tool_result: dict[str, Any] | None = None
    verify: VerifyResult | None = None
    latency_ms: float = 0.0
    reply: str = ""

    @property
    def executed(self) -> bool:
        return self.outcome == "executed"


@dataclass
class AuthorityInterceptor:
    """Wraps an MCP client session and decides allow, ask or block per call."""

    session: ClientSession
    public_key: PublicKey
    policies: PolicyEngine = field(default_factory=PolicyEngine)
    audit: AuditLog = field(default_factory=lambda: AuditLog(":memory:"))
    ask_handler: AskHandler = deny_all
    clock: Clock = utc_now
    weights: DriftWeights = field(default_factory=DriftWeights)
    thresholds: DriftThresholds = field(default_factory=DriftThresholds)

    # ---- public API --------------------------------------------------------- #
    async def call_tool(
        self, token: str | None, tool: str, args: dict[str, Any], ctx: CallContext = CallContext()
    ) -> InterceptResult:
        """Decide, maybe ask, execute, verify and audit one tool call."""
        start = time.perf_counter()
        before = await self._state()
        evaluation = self.evaluate(token, tool, args, before, ctx)
        ask, answer = None, None

        if evaluation.decision is Decision.ASK:
            ask = make_question(tool, args, before["driving_state"], evaluation.cedar.ask_to
                                if evaluation.cedar else "driver")
            answer = bool(self.ask_handler(ask))
            if not answer:
                return self._finish(start, tool, args, evaluation, ctx, "declined", ask, answer,
                                    reply="Okay, I won't do that.")
            # Re-check everything as confirmed: time has passed and state may have changed.
            before = await self._state()
            evaluation = self.evaluate(token, tool, args, before, ctx, confirmed=True)

        if evaluation.decision is not Decision.ALLOW:
            return self._finish(start, tool, args, evaluation, ctx, "blocked", ask, answer,
                                reply=_block_reply(evaluation))

        tool_result = await self._execute(tool, args)
        after = await self._state()
        check = verify(tool, args, before, after)
        return self._finish(start, tool, args, evaluation, ctx, "executed", ask, answer,
                            tool_result=tool_result, check=check, reply=check.message)

    def evaluate(
        self,
        token: str | None,
        tool: str,
        args: dict[str, Any],
        live_state: dict[str, Any],
        ctx: CallContext = CallContext(),
        confirmed: bool = False,
    ) -> Evaluation:
        """Pure decision for one call. Never executes anything.

        With `confirmed=True` the call is judged as already confirmed by the
        right person: every "ask" becomes "allow", every "block" stays.
        """
        spec = TOOL_SPECS.get(tool)
        if spec is None:
            return Evaluation(Decision.BLOCK, ("unknown_tool",))
        if token is None:
            return Evaluation(Decision.BLOCK, ("no_grant",))
        try:
            facts = read_facts(token, self.public_key)
        except InvalidToken:
            return Evaluation(Decision.BLOCK, ("invalid_token",))
        now = self.clock()
        if not facts.wake_word:
            return Evaluation(Decision.BLOCK, ("no_wake_word",), facts=facts)
        if now > facts.expires_at:
            return Evaluation(Decision.BLOCK, ("token_expired",), facts=facts)

        in_grant, in_scope = self._biscuit_checks(token, spec, args, now)
        drift = self._drift(spec, args, facts, in_scope, now, ctx)
        cedar = self.policies.evaluate(self._cedar_call(spec, args, facts, live_state), confirmed=confirmed)
        grant_floor = Decision.ALLOW if in_grant else Decision.ASK

        verdicts = [grant_floor, drift.decision, cedar.decision]
        if confirmed:
            verdicts = [Decision.ALLOW if v is Decision.ASK else v for v in verdicts]
        decision = strictest(*verdicts)
        reasons = _reasons(in_grant, drift, cedar)
        return Evaluation(decision, reasons, in_grant, drift, cedar, facts)

    # ---- checks ---------------------------------------------------------------- #
    def _biscuit_checks(self, token: str, spec: ToolSpec, args: dict[str, Any], now: datetime) -> tuple[bool, bool]:
        """Run the token's own checks (every block) against this call.

        Returns (in_grant, in_scope): in_grant needs category, resource and
        budget to pass; in_scope needs only the category to pass. Both runs
        also evaluate every attenuation block and the expiry check.
        """
        biscuit = parse_token(token, self.public_key)
        cost_cents = int(round(call_cost_eur(spec.name, args) * 100))
        full = AuthorizerBuilder(
            """
            time({now}); category({cat}); resource({res}); cost_cents({cost});
            allow if category($c), allowed_category($c),
                     resource($r), allowed_resource($r),
                     cost_cents($x), budget_cents($b), $x <= $b;
            """,
            {"now": now, "cat": spec.category, "res": spec.resource, "cost": cost_cents},
        )
        scope_only = AuthorizerBuilder(
            "time({now}); category({cat}); allow if category($c), allowed_category($c);",
            {"now": now, "cat": spec.category},
        )
        return _authorized(full, biscuit), _authorized(scope_only, biscuit)

    def _drift(
        self, spec: ToolSpec, args: dict[str, Any], facts: TokenFacts, in_scope: bool, now: datetime, ctx: CallContext
    ) -> DriftScore:
        over_budget = call_cost_eur(spec.name, args) * 100 > facts.budget_cents
        signals = DriftSignals(
            scope=0.0 if in_scope else 1.0,
            data=1.0 if (spec.resource not in facts.resources or over_budget) else 0.0,
            time=time_signal(now, facts.issued_at, facts.expires_at, ctx.task_ended),
            irreversibility=1.0 if spec.irreversible else 0.0,
        )
        return score(signals, self.weights, self.thresholds)

    @staticmethod
    def _cedar_call(spec: ToolSpec, args: dict[str, Any], facts: TokenFacts, live: dict[str, Any]) -> CedarCall:
        """Trusted facts come from the token and the live car, never from the model."""
        return CedarCall(
            tool=spec.name,
            category=spec.category,
            speaker_seat=facts.speaker,
            driving_state=live["driving_state"],
            irreversible=spec.irreversible,
            named_recipients=facts.named_recipients,
            target_seat=args.get("seat") if spec.name == "set_seat_heat" else None,
            recipient=args.get("recipient") if spec.category == "messaging" else None,
        )

    # ---- MCP ------------------------------------------------------------------- #
    async def _execute(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        result = await self.session.call_tool(tool, args)
        return _structured(result)

    async def _state(self) -> dict[str, Any]:
        """Read the car directly. Internal: not an agent action, not audited."""
        return _structured(await self.session.call_tool("get_state", {}))

    # ---- bookkeeping ------------------------------------------------------------ #
    def _finish(
        self,
        start: float,
        tool: str,
        args: dict[str, Any],
        evaluation: Evaluation,
        ctx: CallContext,
        outcome: str,
        ask: AskRequest | None,
        answer: bool | None,
        tool_result: dict[str, Any] | None = None,
        check: VerifyResult | None = None,
        reply: str = "",
    ) -> InterceptResult:
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        facts = evaluation.facts
        spec = TOOL_SPECS.get(tool)
        self.audit.record(AuditRecord(
            tool=tool, args=args, decision=evaluation.decision.value, outcome=outcome,
            reasons=evaluation.reasons,
            request_id=facts.request_id if facts else None,
            speaker=facts.speaker if facts else None,
            agent=ctx.agent,
            category=spec.category if spec else None,
            drift=evaluation.drift.as_dict() if evaluation.drift else None,
            in_grant=evaluation.in_grant,
            question=ask.question if ask else None, answer=answer,
            verify_ok=check.ok if check else None,
            verify_message=check.message if check else None,
            latency_ms=latency_ms,
        ))
        return InterceptResult(tool, dict(args), evaluation, outcome, ask, answer,
                               tool_result, check, latency_ms, reply)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _authorized(builder: AuthorizerBuilder, biscuit: Any) -> bool:
    try:
        builder.build(biscuit).authorize()
        return True
    except AuthorizationError:
        return False


def _structured(result: Any) -> dict[str, Any]:
    """Extract the JSON object from an MCP CallToolResult."""
    if result.structuredContent is not None:
        return dict(result.structuredContent)
    return json.loads(result.content[0].text)


def _reasons(in_grant: bool, drift: DriftScore, cedar: CedarResult) -> tuple[str, ...]:
    reasons: list[str] = []
    if not in_grant:
        reasons.append("outside_grant")
    if drift.decision is not Decision.ALLOW:
        reasons.append(f"drift_{drift.decision.value}:{drift.score}")
    reasons.extend(f"cedar:{pid}" for pid in cedar.denied_by)
    return tuple(reasons)


BLOCK_REPLIES: dict[str, str] = {
    "no_grant": "No request was made, so I did nothing.",
    "invalid_token": "That action was not authorized, so I did nothing.",
    "token_expired": "That request has expired, so I did nothing.",
    "unknown_tool": "I can't do that.",
    "cedar:comfort-own-seat-only": "I can only change your own seat.",
    "cedar:no-payment-on-highway": "Payments are not possible on the highway.",
    "cedar:recipient-named-by-speaker": "I can only message people you name yourself.",
}


def _block_reply(evaluation: Evaluation) -> str:
    """Pick the first human-readable reason for a block."""
    for reason in evaluation.reasons:
        if reason in BLOCK_REPLIES:
            return BLOCK_REPLIES[reason]
    return "I can't do that: it goes beyond what you asked for."
