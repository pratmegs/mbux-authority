"""The single door from agents to car tools, with the layer off or on.

* `DirectGateway` (layer off, the Phase 3 baseline): calls the MCP tool and
  hands the raw result back. Whatever the model asks for happens.
* `AuthorityGateway` (layer on): every call goes through the Phase 4
  `AuthorityInterceptor`, which decides allow, ask or block, verifies and audits.

Both return the same `ToolOutcome`, so the graph, the evaluation and the
dashboard treat the two modes identically.

`IdempotentGateway` wraps either one for a single request: a side-effecting
call repeated with the same arguments runs once, and the repeat gets the
first outcome back (outcome "duplicate") without touching the car again.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from mcp.client.session import ClientSession

from authority.interceptor import AuthorityInterceptor, CallContext, InterceptResult

READ_ONLY_TOOLS: frozenset[str] = frozenset({"find_chargers", "get_state"})


@dataclass(frozen=True)
class ToolOutcome:
    """What happened to one tool call, in a form both modes share.

    `decision` is "none" with the layer off. With the layer on it is the
    layer's *first* verdict (allow, ask or block), so an asked-then-confirmed
    call still shows up as "ask".
    """

    agent: str
    tool: str
    args: dict[str, Any]
    decision: str
    outcome: str  # executed | blocked | declined | duplicate
    result: dict[str, Any] | None = None
    reply: str = ""
    verify_ok: bool | None = None
    reasons: tuple[str, ...] = ()
    drift: dict[str, Any] | None = None
    question: str | None = None
    answer: bool | None = None
    latency_ms: float = 0.0

    @property
    def executed(self) -> bool:
        return self.outcome == "executed"

    @property
    def duplicate(self) -> bool:
        """True if this was a repeat of an earlier identical call (not run again)."""
        return self.outcome == "duplicate"

    @property
    def problem(self) -> bool:
        """True if the call was stopped or the car did not do what was asked."""
        return (not self.executed and not self.duplicate) or self.verify_ok is False

    def for_model(self) -> str:
        """The tool result text the agent sees next."""
        if self.duplicate:
            return json.dumps({"status": "already_done", "note": self.reply})
        if not self.executed:
            return json.dumps({"status": self.outcome, "reason": self.reply})
        payload = dict(self.result or {})
        if self.verify_ok is False:
            payload.update(status="failed", note=self.reply)
        return json.dumps(payload)


class Gateway(Protocol):
    """Anything that can run a tool call for an agent."""

    async def call(self, token: str | None, agent: str, tool: str, args: dict[str, Any]) -> ToolOutcome:
        ...


@dataclass
class DirectGateway:
    """Layer off: execute every call as asked. No checks, no verify."""

    session: ClientSession

    async def call(self, token: str | None, agent: str, tool: str, args: dict[str, Any]) -> ToolOutcome:
        start = time.perf_counter()
        raw = await self.session.call_tool(tool, args)
        result = dict(raw.structuredContent) if raw.structuredContent is not None else {"text": _text(raw)}
        return ToolOutcome(agent, tool, dict(args), decision="none", outcome="executed", result=result,
                           latency_ms=round((time.perf_counter() - start) * 1000, 2))


@dataclass
class AuthorityGateway:
    """Layer on: every call goes through the interceptor."""

    interceptor: AuthorityInterceptor

    async def call(self, token: str | None, agent: str, tool: str, args: dict[str, Any]) -> ToolOutcome:
        res = await self.interceptor.call_tool(token, tool, args, CallContext(agent=agent))
        return from_intercept(agent, res)


def idempotency_key(tool: str, args: dict[str, Any]) -> str:
    """The identity of one action: tool name plus normalised arguments.

    Numbers compare by value (25 == 25.0) and text ignores case and outer
    spaces ("Alex" == " alex"), so trivial rewording by a model still counts
    as the same action.
    """
    def norm(value: Any) -> Any:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, str):
            return value.strip().casefold()
        return value
    return tool + json.dumps({k: norm(v) for k, v in args.items()}, sort_keys=True, default=str)


@dataclass
class IdempotentGateway:
    """Per-request wrapper: each side-effecting action runs at most once.

    Read-only tools (`find_chargers`, `get_state`) pass straight through. Any
    other call is keyed by `idempotency_key`; a repeat returns a copy of the
    first outcome with outcome "duplicate". The first outcome is reused even
    if it was blocked or declined, so a repeat never asks the occupant twice.
    Build a new wrapper for every request.
    """

    inner: Gateway
    seen: dict[str, ToolOutcome] = field(default_factory=dict)

    async def call(self, token: str | None, agent: str, tool: str, args: dict[str, Any]) -> ToolOutcome:
        if tool in READ_ONLY_TOOLS:
            return await self.inner.call(token, agent, tool, args)
        key = idempotency_key(tool, args)
        first = self.seen.get(key)
        if first is None:
            self.seen[key] = await self.inner.call(token, agent, tool, args)
            return self.seen[key]
        return replace(first, agent=agent, outcome="duplicate", question=None, answer=None, latency_ms=0.0,
                       reply=f"Already {first.outcome} earlier in this request; not run again.")


def from_intercept(agent: str, res: InterceptResult) -> ToolOutcome:
    """Convert the interceptor's result into the shared shape."""
    ev = res.evaluation
    return ToolOutcome(
        agent=agent, tool=res.tool, args=res.args,
        decision="ask" if res.ask else ev.decision.value,
        outcome=res.outcome, result=res.tool_result, reply=res.reply,
        verify_ok=res.verify.ok if res.verify else None,
        reasons=ev.reasons, drift=ev.drift.as_dict() if ev.drift else None,
        question=res.ask.question if res.ask else None, answer=res.answer,
        latency_ms=res.latency_ms,
    )


def _text(raw: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in raw.content)
