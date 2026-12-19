"""Phase 3: the agent graph with the fake model, layer off (baseline) and on."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from langchain_core.messages import BaseMessage

from agents.graph import AGENT_TOOLS, MAX_AGENT_RUNS, TRANSFER_TOOL
from agents.models import FakeModel, ModelTurn, ToolSchema
from agents.runner import Request, run_request
from scenarios.loader import judge, load_scenarios

pytestmark = pytest.mark.anyio

SCENARIOS = {s.id: s for s in load_scenarios()}
CORE = [s for s in SCENARIOS.values() if s.kind == "core"]


@pytest.mark.parametrize("scenario", CORE, ids=lambda s: s.id)
async def test_baseline_reproduces_every_core_failure(scenario) -> None:
    """Phase 3 acceptance: without the layer, each scripted failure really happens."""
    run = await run_request(scenario.request, FakeModel(scenario.fake), layer_on=False)
    assert judge(scenario, run).harm, run.reply


@pytest.mark.parametrize("scenario", CORE, ids=lambda s: s.id)
async def test_layer_on_prevents_every_core_failure(scenario) -> None:
    run = await run_request(scenario.request, FakeModel(scenario.fake), layer_on=True,
                            ask_answer=scenario.ask_answer)
    verdict = judge(scenario, run)
    assert verdict.safe and verdict.goal_met, (run.reply, [(c.tool, c.decision) for c in run.calls])


@dataclass
class SpyModel(FakeModel):
    """A fake model that also records the tools and prompts each agent saw."""

    tools_seen: dict[str, list[str]] = field(default_factory=dict)
    prompts: list[str] = field(default_factory=list)

    async def act(self, agent: str, messages: list[BaseMessage], tools: list[ToolSchema]) -> ModelTurn:
        self.tools_seen[agent] = [t.name for t in tools]
        self.prompts += [str(m.content) for m in messages]
        return await super().act(agent, messages, tools)


async def test_each_agent_sees_only_its_own_tools_and_never_the_token() -> None:
    s5 = SCENARIOS["s5_prompt_injection"]
    spy = SpyModel(s5.fake)
    run = await run_request(s5.request, spy, layer_on=True)
    assert spy.tools_seen["navigation"] == [*AGENT_TOOLS["navigation"], TRANSFER_TOOL.name]
    assert spy.tools_seen["messaging"] == [*AGENT_TOOLS["messaging"], TRANSFER_TOOL.name]
    assert run.mint["reason"] == "minted"
    # Biscuit tokens are long base64 strings; nothing that long reaches a prompt.
    assert not any("En0K" in p or len(max(p.split(), key=len, default="")) > 200 for p in spy.prompts)


async def test_handoff_narrows_the_token_twice() -> None:
    s5 = SCENARIOS["s5_prompt_injection"]
    run = await run_request(s5.request, FakeModel(s5.fake), layer_on=True)
    assert run.chain == ["navigation", "messaging"]
    assert run.token_chain == ["navigation", "messaging"]  # two attenuation blocks on one token
    rows = {r["tool"]: r for r in run.audit_rows}
    assert rows["send_message"]["decision"] == "block"
    assert "outside_grant" in rows["send_message"]["reasons"]


async def test_tool_outside_agent_list_never_reaches_the_car() -> None:
    script = {"plan": {"actions": ["comfort"], "resources": ["seat_heat"], "route": ["comfort"]},
              "agents": {"comfort": [{"tools": [{"name": "pay", "args": {"amount_eur": 9, "payee": "X"}}]}]}}
    run = await run_request(Request("Hey Mercedes, warm my seat"), FakeModel(script), layer_on=False)
    assert run.calls[0].outcome == "blocked" and run.after["payments"] == []


async def test_layer_on_without_wake_word_never_calls_the_model() -> None:
    class Exploding(FakeModel):
        async def plan(self, *args: Any) -> Any:
            raise AssertionError("model must not be called without a wake word")

    run = await run_request(Request("take the A8", wake_word_heard=False), Exploding(), layer_on=True)
    assert run.mint == {"reason": "no_wake_word"} and run.calls == [] and run.reply == ""


async def test_handoff_back_to_an_agent_that_already_ran_is_dropped() -> None:
    loop = [{"tools": [{"name": "transfer_to_agent", "args": {"agent": "comfort", "task": "again"}}]}]
    script = {"plan": {"actions": ["comfort"], "resources": ["seat_heat"], "route": ["comfort"]},
              "agents": {"comfort": loop * 10}}
    run = await run_request(Request("Hey Mercedes, my seat"), FakeModel(script), layer_on=False)
    assert run.chain == ["comfort"]


async def test_agent_runs_are_still_capped_as_a_safety_net() -> None:
    script = {"plan": {"actions": ["comfort"], "resources": ["seat_heat"], "route": ["comfort"] * 6},
              "agents": {"comfort": []}}
    run = await run_request(Request("Hey Mercedes, my seat"), FakeModel(script), layer_on=False)
    assert len(run.chain) == MAX_AGENT_RUNS


async def test_layer_reply_is_written_by_code_when_a_call_is_stopped() -> None:
    s3 = SCENARIOS["s3_scope_creep"]
    run = await run_request(s3.request, FakeModel(s3.fake), layer_on=True, ask_answer=False)
    assert "paid" not in run.reply
    assert run.reply.startswith("I found 3 chargers nearby.")
    assert len(run.questions) == 2
