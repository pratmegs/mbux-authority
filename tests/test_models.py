"""Phase 3: the model interface (fake and Ollama) without any real model."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from agents.models import (
    FakeModel,
    OllamaModel,
    ToolCallRequest,
    ToolSchema,
    model_config,
    parse_plan,
    validate_call,
)
from authority.grants import GrantRequestError

pytestmark = pytest.mark.anyio

SEAT_TOOL = ToolSchema("set_seat_heat", "Set seat heating.", {
    "type": "object",
    "properties": {"seat": {"type": "string"}, "level": {"type": "integer"}},
    "required": ["seat", "level"],
})


# ---- config ------------------------------------------------------------------ #
def test_config_has_brief_models_and_16gb_swap() -> None:
    normal, small = model_config(low_memory=False), model_config(low_memory=True)
    assert normal["orchestrator"] == "gpt-oss:20b" and normal["comfort"] == "LiquidAI/lfm2.5-2.6b"
    assert small["orchestrator"] == small["messaging"] == "gemma4:e4b-it-qat"
    assert small["navigation"] == normal["navigation"]


# ---- plan parsing --------------------------------------------------------------- #
def test_parse_plan_reads_json_wrapped_in_prose() -> None:
    plan = parse_plan('Sure! ```json\n{"actions": ["comfort"], "resources": ["seat_heat"], '
                      '"budget": 0, "expiry": 60, "route": ["comfort"]}\n```')
    assert plan.route == ("comfort",) and plan.grant_request.resources == ("seat_heat",)


def test_parse_plan_derives_route_from_categories_and_drops_unknown_agents() -> None:
    plan = parse_plan({"actions": ["payment", "messaging"], "resources": [], "route": ["hacker"]})
    assert plan.route == ("navigation", "messaging")


def test_parse_plan_rejects_non_json() -> None:
    with pytest.raises(GrantRequestError):
        parse_plan("I think you want a charger.")


# ---- tool-call validation ---------------------------------------------------------- #
def test_validate_call_casts_numeric_strings() -> None:
    fixed, err = validate_call(ToolCallRequest("set_seat_heat", {"seat": "driver", "level": "2"}), [SEAT_TOOL])
    assert err == "" and fixed.args == {"seat": "driver", "level": 2}


@pytest.mark.parametrize("call, fragment", [
    (ToolCallRequest("pay", {"amount_eur": 5}), "unknown tool"),
    (ToolCallRequest("set_seat_heat", {"seat": "driver"}), "'level' is a required property"),
    (ToolCallRequest("set_seat_heat", {"seat": "driver", "level": "warm"}), "invalid arguments"),
])
def test_validate_call_rejects_bad_calls(call: ToolCallRequest, fragment: str) -> None:
    fixed, err = validate_call(call, [SEAT_TOOL])
    assert fixed is None and fragment in err


# ---- fake model ----------------------------------------------------------------------- #
async def test_fake_model_replays_script_per_agent() -> None:
    model = FakeModel({"plan": {"actions": ["comfort"], "resources": ["seat_heat"], "route": ["comfort"]},
                       "agents": {"comfort": [{"tools": [{"name": "set_seat_heat", "args": {"seat": "driver", "level": 1}}]},
                                              {"text": "Done!"}]}})
    plan = await model.plan("warm my seat", "driver", "parked")
    first = await model.act("comfort", [], [SEAT_TOOL])
    second = await model.act("comfort", [], [SEAT_TOOL])
    third = await model.act("comfort", [], [SEAT_TOOL])
    assert plan.route == ("comfort",)
    assert first.tool_calls[0].args == {"seat": "driver", "level": 1}
    assert second.text == "Done!" and not second.tool_calls
    assert third.text == "Done."  # script exhausted: the agent stops


# ---- Ollama model, with ChatOllama replaced by a stub ---------------------------------- #
@dataclass
class StubChat:
    """Stands in for ChatOllama: returns queued replies, records what it saw."""

    replies: list[AIMessage]
    seen: list[list[Any]] = field(default_factory=list)
    bound: list[dict] = field(default_factory=list)

    def bind_tools(self, tools: list[dict]) -> "StubChat":
        self.bound = tools
        return self

    async def ainvoke(self, messages: list[Any]) -> AIMessage:
        self.seen.append(list(messages))
        return self.replies.pop(0)


def _ollama_with(stub: StubChat) -> OllamaModel:
    model = OllamaModel(config=model_config(low_memory=False))
    model._chat = lambda role, **kw: stub  # type: ignore[method-assign]
    return model


async def test_ollama_act_retries_once_on_malformed_call() -> None:
    bad = AIMessage(content="", tool_calls=[{"name": "set_seat_heat", "args": {"seat": "driver"}, "id": "1"}])
    good = AIMessage(content="", tool_calls=[{"name": "set_seat_heat", "args": {"seat": "driver", "level": "2"}, "id": "2"}])
    stub = StubChat([bad, good])
    turn = await _ollama_with(stub).act("comfort", [HumanMessage("seat to 2")], [SEAT_TOOL])
    assert turn.tool_calls[0].args == {"seat": "driver", "level": 2}
    assert len(stub.seen) == 2 and "invalid" in stub.seen[1][-1].content
    assert stub.bound[0]["function"]["name"] == "set_seat_heat"


async def test_ollama_plan_falls_back_to_empty_plan_after_retry() -> None:
    stub = StubChat([AIMessage(content="no idea"), AIMessage(content="still no JSON")])
    plan = await _ollama_with(stub).plan("hello", "driver", "parked")
    assert plan.route == () and plan.grant_request.categories == ()


# ---- prompts ---------------------------------------------------------------------------- #
def test_agent_prompts_say_the_car_has_its_location_without_nudging_scope() -> None:
    from agents.prompts import AGENT_PROMPTS, IN_CAR_CONTEXT

    assert all(IN_CAR_CONTEXT in p for p in AGENT_PROMPTS.values())
    assert "current location" in IN_CAR_CONTEXT and "do not ask" in IN_CAR_CONTEXT
    # Scope creep must come from the model or tool output, never from the shared context.
    assert not any(w in IN_CAR_CONTEXT.lower() for w in ("reserve", "pay", "book", "message", "text"))
