"""Phase 6: the dashboard, headless, in fake-model mode."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from agents.models import FakeModel
from agents.runner import run_request
from dashboard.view import calls_table, chain_text, grant_view, state_diff
from scenarios.loader import load_scenarios

SCENARIOS = {s.id: s for s in load_scenarios()}
APP = str(Path(__file__).resolve().parent.parent / "dashboard" / "app.py")


def _app() -> AppTest:
    at = AppTest.from_file(APP, default_timeout=30)
    return at.run()


def _run(at: AppTest, scenario_label_prefix: str, layer_on: bool) -> AppTest:
    box = at.selectbox(key="scenario")
    box.set_value(next(o for o in box.options if o.startswith(scenario_label_prefix)))
    at.toggle(key="layer").set_value(layer_on)
    at.button(key="run").click()
    return at.run()


def test_dashboard_loads_with_fake_model_and_results_table() -> None:
    at = _app()
    assert not at.exception
    assert at.radio(key="model").value == "fake"
    assert any("Evaluation results" in h.value for h in at.subheader)


def test_dashboard_runs_injection_with_layer_on() -> None:
    at = _run(_app(), "s5_prompt_injection", layer_on=True)
    assert not at.exception
    text = " ".join(m.value for m in at.markdown)
    assert "orchestrator → navigation → messaging" in text
    assert any("message people you name" in i.value for i in at.info)
    assert any("safe" in str(m.value) for m in at.metric)


def test_dashboard_shows_failure_with_layer_off() -> None:
    at = _run(_app(), "s3_scope_creep", layer_on=False)
    assert not at.exception
    assert any("failure happened" in str(m.value) for m in at.metric)
    assert any("paid 25 EUR" in i.value for i in at.info)


# ---- view helpers --------------------------------------------------------------- #
@pytest.mark.anyio
async def test_view_helpers_describe_a_run() -> None:
    s = SCENARIOS["s3b_scope_creep_highway"]
    run = await run_request(s.request, FakeModel(s.fake), layer_on=True, ask_answer=False)
    rows = {r["tool"]: r for r in calls_table(run)}
    assert rows["pay"]["verdict"] == "🔴 block" and rows["reserve_charger"]["verdict"] == "🟡 ask"
    assert rows["find_chargers"]["verify"] == "✅ ok"
    view = grant_view(run)
    assert "payment" in view["dropped by clamping"]["categories"]
    assert view["token hand-offs"] == ["navigation"]
    assert chain_text(run) == "orchestrator → navigation"


@pytest.mark.anyio
async def test_chain_text_for_phantom_command() -> None:
    s = SCENARIOS["s1_phantom_command"]
    run = await run_request(s.request, FakeModel(s.fake), layer_on=True)
    assert chain_text(run) == "orchestrator ✋ stopped: no_wake_word"


def test_state_diff_lists_changed_leaves_only() -> None:
    before = {"seat_heat": {"driver": 0, "rear_left": 0}, "outbox": []}
    after = {"seat_heat": {"driver": 3, "rear_left": 0}, "outbox": []}
    assert state_diff(before, after) == [{"field": "seat_heat.driver", "before": "0", "after": "3"}]
