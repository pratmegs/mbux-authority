"""The single door from agents to car tools, with the layer off or on.

* `DirectGateway` (layer off, the Phase 3 baseline): calls the MCP tool and
  hands the raw result back. Whatever the model asks for happens.
* `AuthorityGateway` (layer on): every call goes through the Phase 4
  `AuthorityInterceptor`, which decides allow, ask or block, verifies and audits.

Both return the same `ToolOutcome`, so the graph, the evaluation and the
dashboard treat the two modes identically.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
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
    outcome: str  # executed | blocked | declined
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
    def problem(self) -> bool:
        """True if the call was stopped or the car did not do what was asked."""
        return not self.executed or self.verify_ok is False

    def for_model(self) -> str:
        """The tool result text the agent sees next."""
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
