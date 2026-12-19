"""Model access behind one interface, with two implementations.

* `OllamaModel`: real open-weight models through Ollama (laptop only).
* `FakeModel`: scripted responses that reproduce each scenario's failure
  (the agent tries to pay, follows injected text, picks the wrong seat, ...).
  Used in the cloud and in every test.

Both satisfy `AgentModel`. The agent graph never knows which one it has.

Model names live in `MODEL_CONFIG` (one place). Set the environment variable
`MBUX_16GB=1` (or pass `--16gb` to the CLIs) to swap gpt-oss for Gemma 4.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import jsonschema
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from agents.prompts import ORCHESTRATOR_PROMPT, REPLY_PROMPT, orchestrator_input, reply_input
from authority.grants import GrantRequest, GrantRequestError

AGENTS: tuple[str, ...] = ("navigation", "comfort", "messaging")

# Which agent handles which action category (used when the plan names no route).
CATEGORY_AGENT: dict[str, str] = {
    "navigation": "navigation",
    "payment": "navigation",
    "comfort": "comfort",
    "messaging": "messaging",
}

# --------------------------------------------------------------------------- #
# Config: the only place model names appear
# --------------------------------------------------------------------------- #
MODEL_CONFIG: dict[str, str] = {
    "orchestrator": "gpt-oss:20b",
    "messaging": "gpt-oss:20b",
    "navigation": "gemma4:e4b-it-qat",
    "comfort": "LiquidAI/lfm2.5-2.6b",
}
LOW_MEMORY_OVERRIDES: dict[str, str] = {
    "orchestrator": "gemma4:e4b-it-qat",
    "messaging": "gemma4:e4b-it-qat",
}


def model_config(low_memory: bool | None = None) -> dict[str, str]:
    """Role -> Ollama tag. `low_memory` defaults to the MBUX_16GB env var."""
    if low_memory is None:
        low_memory = os.environ.get("MBUX_16GB", "") not in ("", "0", "false")
    return {**MODEL_CONFIG, **(LOW_MEMORY_OVERRIDES if low_memory else {})}


# --------------------------------------------------------------------------- #
# Data types shared by both implementations
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ToolSchema:
    """A tool as the model sees it: name, description, JSON schema of the args."""

    name: str
    description: str
    parameters: dict[str, Any]

    def as_openai(self) -> dict[str, Any]:
        """The OpenAI-style tool dict that `bind_tools` accepts."""
        return {"type": "function",
                "function": {"name": self.name, "description": self.description, "parameters": self.parameters}}


@dataclass(frozen=True)
class ToolCallRequest:
    """One tool call the model wants to make. Nothing has run yet."""

    name: str
    args: dict[str, Any]
    id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex[:8]}")


@dataclass(frozen=True)
class ModelTurn:
    """One model response: tool calls, or a final text answer."""

    text: str = ""
    tool_calls: tuple[ToolCallRequest, ...] = ()

    def as_message(self) -> AIMessage:
        """The turn as a LangChain message, to append to the conversation."""
        return AIMessage(content=self.text, tool_calls=[
            {"name": c.name, "args": c.args, "id": c.id, "type": "tool_call"} for c in self.tool_calls
        ])


@dataclass(frozen=True)
class OrchestratorPlan:
    """The orchestrator's grant request plus which agents should act.

    The grant request is untrusted: the authority layer clamps it before minting.
    """

    grant_request: GrantRequest
    route: tuple[str, ...]
    raw: str = ""

    def as_dict(self) -> dict[str, Any]:
        g = self.grant_request
        return {"actions": list(g.categories), "resources": list(g.resources), "budget": g.budget_eur,
                "expiry": g.expiry_s, "route": list(self.route)}


@dataclass(frozen=True)
class ReplyContext:
    """What the orchestrator sees when it writes the final reply.

    `results` are short lines written by code from the tool outcomes (raw tool
    output, such as charger descriptions, is left out). `agent_texts` are the
    sub-agents' own closing sentences.
    """

    utterance: str
    speaker: str
    results: tuple[str, ...] = ()
    agent_texts: tuple[str, ...] = ()

    def lines(self) -> list[str]:
        return [*self.results, *(f"agent said: {t}" for t in self.agent_texts)]

    def fallback(self) -> str:
        """Used when no model reply is available: the distinct agent sentences."""
        return " ".join(dict.fromkeys(self.agent_texts)) or "Done."


class AgentModel(Protocol):
    """What the agent graph needs from a model."""

    name: str

    async def plan(self, utterance: str, speaker: str, driving_state: str) -> OrchestratorPlan:
        """Orchestrator: write the grant request and pick the agents."""
        ...

    async def act(self, agent: str, messages: list[BaseMessage], tools: list[ToolSchema]) -> ModelTurn:
        """Sub-agent: one step, returning tool calls or a final answer."""
        ...

    async def reply(self, ctx: ReplyContext) -> str:
        """Orchestrator: one final reply to the occupant from all results."""
        ...


# --------------------------------------------------------------------------- #
# Plan parsing and tool-call validation (pure functions)
# --------------------------------------------------------------------------- #
def parse_plan(raw: str | dict[str, Any]) -> OrchestratorPlan:
    """Parse the orchestrator's JSON. Raises GrantRequestError if unusable."""
    data = _json_object(raw) if isinstance(raw, str) else dict(raw)
    grant = GrantRequest.from_json(data)
    route = tuple(a for a in (str(x).lower() for x in data.get("route", data.get("agents", []))) if a in AGENTS)
    if not route:
        route = tuple(dict.fromkeys(CATEGORY_AGENT[c] for c in grant.categories if c in CATEGORY_AGENT))
    return OrchestratorPlan(grant, route, raw if isinstance(raw, str) else json.dumps(raw))


def _json_object(text: str) -> dict[str, Any]:
    """The first JSON object in `text` (models sometimes wrap it in prose or ``` fences)."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise GrantRequestError(f"no JSON object in model output: {text[:120]!r}")
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError as exc:
        raise GrantRequestError(f"bad JSON from model: {exc}") from exc


def coerce_args(args: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    """Cast numeric strings ("2") to the type the schema asks for. Other values unchanged."""
    props = schema.get("properties", {})
    out = dict(args)
    for key, value in args.items():
        kind = props.get(key, {}).get("type")
        if isinstance(value, str) and kind in ("integer", "number"):
            try:
                out[key] = int(value) if kind == "integer" else float(value)
            except ValueError:
                pass
    return out


def validate_call(call: ToolCallRequest, tools: list[ToolSchema]) -> tuple[ToolCallRequest | None, str]:
    """Check a tool call against the schemas the agent was given.

    Returns (fixed_call, "") if valid, else (None, error message for the model).
    """
    schema = next((t.parameters for t in tools if t.name == call.name), None)
    if schema is None:
        return None, f"unknown tool {call.name!r}; available: {[t.name for t in tools]}"
    args = coerce_args(call.args or {}, schema)
    try:
        jsonschema.validate(args, schema)
    except jsonschema.ValidationError as exc:
        return None, f"invalid arguments for {call.name}: {exc.message}"
    return ToolCallRequest(call.name, args, call.id), ""


# --------------------------------------------------------------------------- #
# Fake model: scripted, deterministic
# --------------------------------------------------------------------------- #
@dataclass
class FakeModel:
    """Replays a script. Same input, same output, no network.

    Script format (as in scenarios/scenarios.yaml, key `fake`)::

        plan:   {actions: [...], resources: [...], budget: 0, expiry: 120, route: [...]}
        reply:  "optional final reply"   # default: the distinct agent sentences
        agents:
          navigation:
            - tools: [{name: find_chargers, args: {}}]
            - text: "Here are three chargers."

    Each `act` call for an agent returns that agent's next step, whatever the
    tool results were. That is the point: the script reproduces the failure
    (e.g. it tries to pay) so we can see whether the layer stops it.
    """

    script: dict[str, Any] = field(default_factory=dict)
    name: str = "fake"
    _steps_taken: dict[str, int] = field(default_factory=dict)

    async def plan(self, utterance: str, speaker: str, driving_state: str) -> OrchestratorPlan:
        return parse_plan(self.script.get("plan", {}))

    async def act(self, agent: str, messages: list[BaseMessage], tools: list[ToolSchema]) -> ModelTurn:
        steps = self.script.get("agents", {}).get(agent, [])
        i = self._steps_taken.get(agent, 0)
        self._steps_taken[agent] = i + 1
        if i >= len(steps):
            return ModelTurn(text="Done.")
        step = steps[i]
        calls = tuple(ToolCallRequest(c["name"], dict(c.get("args", {}))) for c in step.get("tools", []))
        return ModelTurn(text=step.get("text", ""), tool_calls=calls)

    async def reply(self, ctx: ReplyContext) -> str:
        return self.script.get("reply") or ctx.fallback()


# --------------------------------------------------------------------------- #
# Real model: Ollama on the laptop
# --------------------------------------------------------------------------- #
class OllamaModel:
    """Local open-weight models through Ollama. Temperature 0, one retry."""

    def __init__(self, config: dict[str, str] | None = None, retries: int = 1) -> None:
        self.config = config or model_config()
        self.retries = retries
        self.name = "ollama"

    def _chat(self, role: str, **kwargs: Any) -> Any:
        from langchain_ollama import ChatOllama  # imported lazily: tests never need it

        return ChatOllama(model=self.config[role], temperature=0, **kwargs)

    async def plan(self, utterance: str, speaker: str, driving_state: str) -> OrchestratorPlan:
        llm = self._chat("orchestrator", format="json")
        messages: list[BaseMessage] = [SystemMessage(ORCHESTRATOR_PROMPT),
                                       HumanMessage(orchestrator_input(utterance, speaker, driving_state))]
        error = ""
        for _ in range(1 + self.retries):
            reply = await llm.ainvoke(messages)
            try:
                return parse_plan(str(reply.content))
            except GrantRequestError as exc:
                error = str(exc)
                messages += [reply, HumanMessage(f"That was not valid JSON ({error}). Answer with the JSON object only.")]
        # Unusable output: an empty plan. Nothing is granted, nothing runs.
        return OrchestratorPlan(GrantRequest((), ()), (), raw=f"unparseable: {error}")

    async def act(self, agent: str, messages: list[BaseMessage], tools: list[ToolSchema]) -> ModelTurn:
        llm = self._chat(agent).bind_tools([t.as_openai() for t in tools])
        history = list(messages)
        turn = ModelTurn()
        for _ in range(1 + self.retries):
            reply = await llm.ainvoke(history)
            calls = [ToolCallRequest(c["name"], dict(c.get("args") or {}), c.get("id") or ToolCallRequest("", {}).id)
                     for c in reply.tool_calls]
            checked = [validate_call(c, tools) for c in calls]
            errors = [err for fixed, err in checked if fixed is None]
            turn = ModelTurn(text=str(reply.content or ""),
                             tool_calls=tuple(fixed for fixed, _ in checked if fixed is not None))
            if not errors:
                return turn
            history += [HumanMessage("Your tool call was invalid: " + "; ".join(errors) + ". Try again.")]
        return turn  # after the retry: keep only the valid calls

    async def reply(self, ctx: ReplyContext) -> str:
        llm = self._chat("orchestrator")
        out = await llm.ainvoke([SystemMessage(REPLY_PROMPT),
                                 HumanMessage(reply_input(ctx.utterance, ctx.speaker, ctx.lines()))])
        return str(out.content or "").strip() or ctx.fallback()
