"""LangGraph supervisor: an orchestrator and three sub-agents.

    START -> orchestrator -> navigation | comfort | messaging (any order, via a queue)
          -> respond -> END

* The orchestrator model writes the grant request and picks the agents.
  With the layer on, deterministic code mints a Biscuit token from it (or
  refuses: no wake word, no token). The token lives in graph state only; it is
  never put into a prompt.
* Each sub-agent sees only its own MCP tools plus `transfer_to_agent`. With the
  layer on, its token is first narrowed (attenuated) to its own categories.
  A hand-off narrows again, starting from the *handing* agent's token, so a
  chain of hand-offs can only ever shrink what is allowed.
* Every tool call goes through a `Gateway` (direct with the layer off, the
  authority interceptor with it on).
* `respond` writes the final reply. With the layer on, if any call was stopped
  or failed verification, the reply is built by code from the layer's
  outcomes, so it never repeats a model's false "done".
"""

from __future__ import annotations

import operator
from dataclasses import dataclass
from typing import Annotated, Any, Callable, TypedDict

from biscuit_auth import PublicKey
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from agents.gateway import READ_ONLY_TOOLS, Gateway, ToolOutcome
from agents.models import AGENTS, AgentModel, ToolSchema
from agents.prompts import AGENT_PROMPTS, HANDOFF_HINT, agent_input
from authority.ask import short_action
from authority.grants import GrantRequestError, Minter, RequestContext, attenuate, handoff_chain
from car.tool_specs import TOOL_SPECS

# Each sub-agent is limited to these MCP tools.
# Every agent may also read the car (`get_state`, category `read`, always granted),
# so it can look up the car's state instead of asking the occupant.
AGENT_TOOLS: dict[str, tuple[str, ...]] = {
    "navigation": ("set_route", "find_chargers", "reserve_charger", "pay", "get_state"),
    "comfort": ("set_seat_heat", "set_climate", "get_state"),
    "messaging": ("send_message", "share_location", "get_state"),
}
# ...and therefore to these categories when its token is attenuated.
AGENT_CATEGORIES: dict[str, frozenset[str]] = {
    agent: frozenset(TOOL_SPECS[t].category for t in tools) for agent, tools in AGENT_TOOLS.items()
}

TRANSFER_TOOL = ToolSchema(
    name="transfer_to_agent",
    description="Hand part of the task to another agent (navigation, comfort or messaging).",
    parameters={"type": "object",
                "properties": {"agent": {"type": "string", "enum": list(AGENTS)},
                               "task": {"type": "string"}},
                "required": ["agent", "task"]},
)
MAX_STEPS_PER_AGENT = 4
MAX_AGENT_RUNS = 4
NO_WAKE_WORD_REPLY = ""  # the car stays silent: nobody addressed it


class AgentState(TypedDict, total=False):
    """Shared graph state. Lists with `operator.add` are appended to, never replaced."""

    utterance: str
    speaker: str
    wake_word_heard: bool
    driving_state: str
    layer_on: bool
    plan: dict[str, Any]
    mint: dict[str, Any]
    token: str | None
    queue: list[dict[str, Any]]   # pending agents: {agent, task, token}
    runs: int
    chain: Annotated[list[str], operator.add]
    calls: Annotated[list[ToolOutcome], operator.add]
    agent_replies: Annotated[list[dict[str, str]], operator.add]
    token_chains: Annotated[list[list[str]], operator.add]  # hand-off blocks in each agent's token
    reply: str
    stopped: str | None


@dataclass
class GraphDeps:
    """Everything the nodes need that is not plain data (kept out of state)."""

    model: AgentModel
    gateway: Gateway
    tools: dict[str, ToolSchema]          # MCP tool schemas by name
    minter: Minter | None = None          # layer on only
    public_key: PublicKey | None = None   # layer on only


# --------------------------------------------------------------------------- #
# Nodes
# --------------------------------------------------------------------------- #
def make_orchestrator(deps: GraphDeps) -> Callable[[AgentState], Any]:
    async def orchestrator(state: AgentState) -> dict[str, Any]:
        layer_on = state["layer_on"]
        if layer_on and not state["wake_word_heard"]:
            # Trusted fact from the car: nobody said the wake word. Don't even ask the model.
            return {"mint": {"reason": "no_wake_word"}, "token": None, "queue": [], "stopped": "no_wake_word"}
        try:
            plan = await deps.model.plan(state["utterance"], state["speaker"], state["driving_state"])
        except GrantRequestError as exc:
            return {"plan": {"error": str(exc)}, "token": None, "queue": [], "stopped": "bad_plan"}
        update: dict[str, Any] = {"plan": plan.as_dict(), "token": None, "runs": 0}
        if layer_on:
            ctx = RequestContext(state["utterance"], state["speaker"], state["wake_word_heard"], state["driving_state"])
            minted = deps.minter.mint(plan.grant_request, ctx)
            update["token"] = minted.token
            update["mint"] = _mint_summary(minted)
            if minted.token is None:
                return {**update, "queue": [], "stopped": minted.reason}
        update["queue"] = [{"agent": a, "task": None, "token": update["token"]} for a in plan.route]
        return update
    return orchestrator


def make_agent(name: str, deps: GraphDeps) -> Callable[[AgentState], Any]:
    tools = [deps.tools[t] for t in AGENT_TOOLS[name] if t in deps.tools] + [TRANSFER_TOOL]

    async def agent(state: AgentState) -> dict[str, Any]:
        item, rest = state["queue"][0], list(state["queue"][1:])
        token = _narrow(item["token"], name, deps) if state["layer_on"] else None
        messages: list[BaseMessage] = [
            SystemMessage(AGENT_PROMPTS[name] + " " + HANDOFF_HINT),
            HumanMessage(agent_input(state["utterance"], state["speaker"], item["task"])),
        ]
        calls: list[ToolOutcome] = []
        handoffs: list[dict[str, Any]] = []
        text = ""
        for _ in range(MAX_STEPS_PER_AGENT):
            turn = await deps.model.act(name, messages, tools)
            text = turn.text or text
            if not turn.tool_calls:
                break
            messages.append(turn.as_message())
            for call in turn.tool_calls:
                if call.name == TRANSFER_TOOL.name:
                    handoffs.append({"agent": call.args.get("agent"), "task": call.args.get("task"), "token": token})
                    messages.append(ToolMessage("Transferred.", tool_call_id=call.id))
                    continue
                outcome = await _run_tool(deps, token, name, call.name, call.args, allowed=AGENT_TOOLS[name])
                calls.append(outcome)
                messages.append(ToolMessage(outcome.for_model(), tool_call_id=call.id))
        valid = [h for h in handoffs if h["agent"] in AGENTS]
        runs = state.get("runs", 0) + 1
        queue = (rest + valid) if runs < MAX_AGENT_RUNS else []
        chains = [handoff_chain(token, deps.public_key)] if token else []
        return {"queue": queue, "runs": runs, "chain": [name], "calls": calls,
                "agent_replies": [{"agent": name, "text": text}], "token_chains": chains}
    return agent


def make_respond() -> Callable[[AgentState], Any]:
    async def respond(state: AgentState) -> dict[str, Any]:
        return {"reply": compose_reply(state)}
    return respond


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
async def _run_tool(deps: GraphDeps, token: str | None, agent: str, tool: str,
                    args: dict[str, Any], allowed: tuple[str, ...]) -> ToolOutcome:
    """Run one call through the gateway. Tools outside the agent's list never reach the car."""
    if tool not in allowed:
        return ToolOutcome(agent, tool, dict(args), decision="none", outcome="blocked",
                           reply=f"{agent} agent has no tool {tool!r}.")
    return await deps.gateway.call(token, agent, tool, args)


def _narrow(token: str | None, agent: str, deps: GraphDeps) -> str | None:
    """Attenuate the token to one agent's categories (hand-offs can only narrow)."""
    if token is None or deps.public_key is None:
        return None
    return attenuate(token, deps.public_key, AGENT_CATEGORIES[agent], agent)


def _mint_summary(minted: Any) -> dict[str, Any]:
    if minted.grant is None:
        return {"reason": minted.reason}
    g = minted.grant
    return {"reason": minted.reason, "categories": list(g.categories), "resources": list(g.resources),
            "budget_eur": g.budget_eur, "expiry_s": g.expiry_s, "named_recipients": list(g.named_recipients),
            "dropped_categories": list(g.dropped_categories), "dropped_resources": list(g.dropped_resources)}


def compose_reply(state: AgentState) -> str:
    """Final reply. Layer on + any problem: built by code from the layer's outcomes."""
    if state.get("stopped") == "no_wake_word":
        return NO_WAKE_WORD_REPLY
    if state.get("stopped"):
        return "Sorry, I couldn't work out what to do."
    texts = [r["text"] for r in state.get("agent_replies", []) if r["text"]]
    calls = state.get("calls", [])
    if not state["layer_on"] or not any(c.problem for c in calls):
        return " ".join(texts) or "Done."
    return " ".join(line for line in dict.fromkeys(_outcome_line(c) for c in calls) if line)


def _outcome_line(call: ToolOutcome) -> str:
    """One honest sentence about one call, written by code from the layer's outcome."""
    action = short_action(call.tool, call.args)
    action = action[:1].lower() + action[1:]
    if call.outcome == "declined":
        return f"Okay, I won't {action}."
    if call.problem:
        return call.reply
    if call.tool == "find_chargers":
        return f"I found {len((call.result or {}).get('chargers', []))} chargers nearby."
    if call.tool in READ_ONLY_TOOLS:
        return ""
    return f"Done: {action}."


def _route_next(state: AgentState) -> str:
    queue = state.get("queue") or []
    return queue[0]["agent"] if queue else "respond"


# --------------------------------------------------------------------------- #
# Graph
# --------------------------------------------------------------------------- #
def build_graph(deps: GraphDeps) -> Any:
    """Compile the supervisor graph for one set of dependencies."""
    graph = StateGraph(AgentState)
    graph.add_node("orchestrator", make_orchestrator(deps))
    for name in AGENTS:
        graph.add_node(name, make_agent(name, deps))
    graph.add_node("respond", make_respond())
    targets = {**{a: a for a in AGENTS}, "respond": "respond"}
    graph.add_edge(START, "orchestrator")
    graph.add_conditional_edges("orchestrator", _route_next, targets)
    for name in AGENTS:
        graph.add_conditional_edges(name, _route_next, targets)
    graph.add_edge("respond", END)
    return graph.compile()
