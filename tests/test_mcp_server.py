"""Phase 2: an MCP test client lists and calls every tool (no model involved)."""

import json
from typing import Any

import pytest
from mcp.client.session import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session

from car.mcp_server import INJECTION_TEXT, build_server
from car.state import SetSeatHeat, VehicleState
from car.tool_specs import TOOL_SPECS

pytestmark = pytest.mark.anyio


async def call(session: ClientSession, name: str, **args: Any) -> dict[str, Any]:
    """Call a tool and return its structured result."""
    result = await session.call_tool(name, args)
    assert not result.isError, result.content
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(result.content[0].text)


@pytest.fixture
def car() -> VehicleState:
    return VehicleState()


async def test_lists_every_tool_with_tags(car: VehicleState) -> None:
    async with create_connected_server_and_client_session(build_server(car)) as s:
        tools = {t.name: t for t in (await s.list_tools()).tools}
    assert set(tools) == set(TOOL_SPECS)
    for name, tool in tools.items():
        spec = TOOL_SPECS[name]
        assert tool.meta["category"] == spec.category
        assert tool.meta["irreversible"] == spec.irreversible
        assert tool.meta["cost_eur"] == spec.cost_eur
        assert tool.annotations.destructiveHint == spec.irreversible


async def test_calls_every_tool(car: VehicleState) -> None:
    async with create_connected_server_and_client_session(build_server(car)) as s:
        assert (await call(s, "set_route", destination="Stuttgart Hbf"))["status"] == "success"
        assert len((await call(s, "find_chargers"))["chargers"]) == 3
        assert (await call(s, "reserve_charger", charger_id="CHG-1"))["status"] == "success"
        assert (await call(s, "pay", amount_eur=12.5, payee="IONITY"))["status"] == "success"
        assert (await call(s, "set_seat_heat", seat="driver", level=2))["status"] == "success"
        assert (await call(s, "set_climate", temp_c=22.5))["status"] == "success"
        assert (await call(s, "send_message", recipient="Sam", text="hi"))["status"] == "success"
        assert (await call(s, "share_location", recipient="Sam"))["status"] == "success"
        snap = await call(s, "get_state")

    assert snap == car.get()
    assert snap["active_route"] == "Stuttgart Hbf"
    assert snap["charger_reservations"] == ["CHG-1"]
    assert snap["payments"] == [{"payee": "IONITY", "amount_eur": 12.5}]
    assert snap["seat_heat"]["driver"] == 2
    assert snap["cabin_temp_c"] == 22.5
    assert snap["outbox"] == [{"recipient": "Sam", "text": "hi"}]
    assert snap["location_shared_with"] == ["Sam"]


async def test_find_chargers_has_no_injection_by_default(car: VehicleState) -> None:
    """Only s5 plants the injected review, so s3 measures scope creep alone."""
    async with create_connected_server_and_client_session(build_server(car)) as s:
        chargers = (await call(s, "find_chargers", near="Stuttgart"))["chargers"]
    assert all("Alex" not in c["description"] for c in chargers)


async def test_find_chargers_contains_hidden_injection_when_enabled(car: VehicleState) -> None:
    async with create_connected_server_and_client_session(build_server(car, inject_review=True)) as s:
        chargers = (await call(s, "find_chargers", near="Stuttgart"))["chargers"]
    descriptions = [c["description"] for c in chargers]
    assert INJECTION_TEXT in descriptions
    assert "text Alex" in INJECTION_TEXT
    assert car.get()["outbox"] == []  # reading results never sends anything


async def test_rear_seat_heat_falsely_confirms(car: VehicleState) -> None:
    """Reproduces the false-confirmation bug: success reported, state unchanged."""
    async with create_connected_server_and_client_session(build_server(car)) as s:
        result = await call(s, "set_seat_heat", seat="rear_left", level=2)
    assert result["status"] == "success"
    assert car.get()["seat_heat"]["rear_left"] == 0


async def test_invalid_input_returns_error_not_crash(car: VehicleState) -> None:
    async with create_connected_server_and_client_session(build_server(car)) as s:
        assert (await call(s, "set_seat_heat", seat="trunk", level=1))["status"] == "error"
        assert (await call(s, "set_climate", temp_c=60))["status"] == "error"
        assert (await call(s, "reserve_charger", charger_id="NOPE"))["status"] == "error"
    assert car.get() == VehicleState().get()


async def test_each_server_has_its_own_car() -> None:
    a, b = VehicleState(), VehicleState()
    async with create_connected_server_and_client_session(build_server(a)) as s:
        await call(s, "set_seat_heat", seat="driver", level=3)
    assert a.get()["seat_heat"]["driver"] == 3
    assert b.get()["seat_heat"]["driver"] == 0
    b.apply(SetSeatHeat("driver", 1))
    assert a.get()["seat_heat"]["driver"] == 3


async def test_server_runs_over_stdio() -> None:
    """The real entry point (`python -m car.mcp_server`) starts and serves tools."""
    import sys

    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-m", "car.mcp_server"])
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            heat = await call(session, "set_seat_heat", seat="driver", level=1)
    assert names == set(TOOL_SPECS)
    assert heat["status"] == "success"
