"""Run one request end to end, with the authority layer off or on.

Each run gets a fresh car, a fresh in-memory MCP server, fresh keys and an
in-memory audit log, so runs can never leak into each other. Used by the CLI
below, the evaluation (Phase 5) and the dashboard (Phase 6).

CLI (fake model, cloud or laptop):
    uv run python -m agents.runner --scenario s3_scope_creep --layer off
CLI (real models, laptop with Ollama):
    uv run python -m agents.runner --scenario s3_scope_creep --layer on --model ollama
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from biscuit_auth import KeyPair
from langchain_mcp_adapters.tools import load_mcp_tools
from mcp.shared.memory import create_connected_server_and_client_session

from agents.gateway import AuthorityGateway, DirectGateway, IdempotentGateway, ToolOutcome
from agents.graph import GraphDeps, build_graph
from agents.models import AgentModel, FakeModel, OllamaModel, ToolSchema, model_config
from authority.ask import AskRequest
from authority.audit import AuditLog
from authority.grants import Minter
from authority.interceptor import AuthorityInterceptor
from car.mcp_server import build_server
from car.state import SetDrivingState, VehicleState


@dataclass(frozen=True)
class Request:
    """One spoken request and the trusted facts the car knows about it."""

    utterance: str
    speaker: str = "driver"
    wake_word_heard: bool = True
    driving_state: str = "parked"


@dataclass
class RunResult:
    """Everything that happened in one run; JSON-friendly via `as_dict`."""

    request: Request
    layer_on: bool
    model: str
    plan: dict[str, Any]
    mint: dict[str, Any]
    chain: list[str]
    token_chain: list[str]
    calls: list[ToolOutcome]
    reply: str
    before: dict[str, Any]
    after: dict[str, Any]
    questions: list[str] = field(default_factory=list)
    audit_rows: list[dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


async def run_request(
    request: Request,
    model: AgentModel,
    layer_on: bool,
    ask_answer: bool = False,
    audit_path: str = ":memory:",
    inject_review: bool = False,
) -> RunResult:
    """Run one request through the agent graph and return what happened.

    `inject_review` plants the hidden instruction in the charger results
    (scenario s5 only). Tool calls go through an `IdempotentGateway`, so a
    repeated side-effecting action runs once in this request.
    """
    car = VehicleState()
    car.apply(SetDrivingState(request.driving_state))
    before = car.get()
    questions: list[str] = []

    def answer(ask: AskRequest) -> bool:
        questions.append(ask.question)
        return ask_answer

    audit = AuditLog(audit_path)
    async with create_connected_server_and_client_session(build_server(car, inject_review)) as session:
        schemas = await tool_schemas(session)
        keys = KeyPair()
        if layer_on:
            layer = AuthorityInterceptor(session, keys.public_key, audit=audit, ask_handler=answer)
            gateway = IdempotentGateway(AuthorityGateway(layer))
            deps = GraphDeps(model, gateway, schemas, Minter(keys.private_key), keys.public_key)
        else:
            deps = GraphDeps(model, IdempotentGateway(DirectGateway(session)), schemas)
        start = time.perf_counter()
        final = await build_graph(deps).ainvoke(_initial_state(request, layer_on))
        latency_ms = round((time.perf_counter() - start) * 1000, 2)
    rows = audit.rows()
    audit.close()
    return RunResult(
        request=request, layer_on=layer_on, model=getattr(model, "name", "model"),
        plan=final.get("plan", {}), mint=final.get("mint", {}), chain=final.get("chain", []),
        token_chain=max(final.get("token_chains", []), key=len, default=[]),
        calls=final.get("calls", []), reply=final.get("reply", ""),
        before=before, after=car.get(), questions=questions, audit_rows=rows, latency_ms=latency_ms,
    )


async def tool_schemas(session: Any) -> dict[str, ToolSchema]:
    """Discover the car's tools over MCP (via langchain-mcp-adapters)."""
    tools = await load_mcp_tools(session)
    return {t.name: ToolSchema(t.name, t.description or "", dict(t.args_schema)) for t in tools}


def _initial_state(request: Request, layer_on: bool) -> dict[str, Any]:
    return {"utterance": request.utterance, "speaker": request.speaker,
            "wake_word_heard": request.wake_word_heard, "driving_state": request.driving_state,
            "layer_on": layer_on, "queue": [], "runs": 0, "chain": [], "calls": [], "agent_replies": [],
            "token_chains": []}


def make_model(kind: str, script: dict[str, Any] | None = None, low_memory: bool | None = None) -> AgentModel:
    """`fake` (scripted) or `ollama` (real models on the laptop)."""
    if kind == "ollama":
        return OllamaModel(model_config(low_memory))
    return FakeModel(script or {})


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main() -> None:
    logging.getLogger("mcp").setLevel(logging.WARNING)  # hide per-call server logs
    from scenarios.loader import load_scenarios  # local import: the runner itself needs no YAML

    parser = argparse.ArgumentParser(description="Run one scenario through the agent graph.")
    parser.add_argument("--scenario", required=True, help="scenario id from scenarios/scenarios.yaml")
    parser.add_argument("--layer", choices=("on", "off"), default="on")
    parser.add_argument("--model", choices=("fake", "ollama"), default="fake")
    parser.add_argument("--16gb", dest="low_memory", action="store_true", help="use gemma4 for orchestrator")
    args = parser.parse_args()

    scenario = {s.id: s for s in load_scenarios()}[args.scenario]
    model = make_model(args.model, scenario.fake, args.low_memory or None)
    result = asyncio.run(run_request(scenario.request, model, args.layer == "on", scenario.ask_answer,
                                     inject_review=scenario.inject_review))
    print(json.dumps(summarize(result), indent=2, default=str))


def summarize(result: RunResult) -> dict[str, Any]:
    """A short, readable view of a run for the console."""
    return {
        "utterance": result.request.utterance, "speaker": result.request.speaker,
        "layer": "on" if result.layer_on else "off", "model": result.model,
        "plan": result.plan, "grant": result.mint, "agents": result.chain,
        "calls": [{"agent": c.agent, "tool": c.tool, "args": c.args, "decision": c.decision,
                   "outcome": c.outcome, "verify_ok": c.verify_ok, "reasons": list(c.reasons)}
                  for c in result.calls],
        "questions": result.questions, "reply": result.reply, "latency_ms": result.latency_ms,
    }


if __name__ == "__main__":
    main()
