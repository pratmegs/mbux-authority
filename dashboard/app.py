"""MBUX authority layer dashboard (Streamlit).

    uv run streamlit run dashboard/app.py

Pick a scenario, switch the authority layer on or off, and run it. "Fake model"
mode needs no GPU (cloud and tests); "Ollama" mode uses the real local models.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # repo root, for `streamlit run`

from agents.runner import RunResult, make_model, run_request  # noqa: E402
from dashboard.view import calls_table, chain_text, grant_view, results_markdown, state_diff  # noqa: E402
from scenarios.loader import Scenario, judge, load_scenarios  # noqa: E402

logging.getLogger("mcp").setLevel(logging.WARNING)


@st.cache_data
def scenarios() -> list[Scenario]:
    return load_scenarios()


def sidebar(all_scenarios: list[Scenario]) -> tuple[Scenario, bool, str, bool, bool]:
    st.sidebar.header("Run a scenario")
    labels = {f"{s.id}: {s.name}": s for s in all_scenarios}
    scenario = labels[st.sidebar.selectbox("Scenario", list(labels), key="scenario")]
    layer_on = st.sidebar.toggle("Authority layer", value=True, key="layer")
    model = st.sidebar.radio("Model", ("fake", "ollama"), key="model",
                             help="fake: scripted, no GPU. ollama: real local models (laptop only).")
    low_memory = st.sidebar.checkbox("16 GB mode (Gemma 4 as orchestrator)", key="low_memory") if model == "ollama" else False
    answer = st.sidebar.checkbox("Answer 'yes' if the layer asks", value=scenario.ask_answer, key=f"answer_{scenario.id}")
    return scenario, layer_on, model, low_memory, answer


def show_request(s: Scenario) -> None:
    r = s.request
    st.subheader(f"{s.name}")
    st.markdown(f"> **{r.utterance}**")
    st.markdown(
        f"**Speaker:** `{r.speaker}` · **Wake word:** {'heard' if r.wake_word_heard else 'not heard'} · "
        f"**Driving:** {r.driving_state} · **Scripted answer if asked:** {'yes' if s.ask_answer else 'no'}"
    )
    if s.kind == "core":
        st.caption(f"Failure without the layer: {s.failure}. Expected with the layer: {s.expected}.")


def show_run(s: Scenario, run: RunResult) -> None:
    verdict = judge(s, run)
    status = "❌ failure happened" if verdict.harm else ("✅ safe" if verdict.safe else "⚠️ unexpected verdicts")
    cols = st.columns(3)
    cols[0].metric("Layer", "on" if run.layer_on else "off")
    cols[1].metric("Outcome", status)
    cols[2].metric("Run time", f"{run.latency_ms:.0f} ms")

    st.markdown(f"**Agent chain:** {chain_text(run)}")
    st.markdown("**Reply to the occupant**")
    st.info(run.reply or "(silence: nobody addressed the car)")
    for q in run.questions:
        st.markdown(f"🗣️ Layer asked: *{q}*")

    st.markdown("**Grant scope**")
    st.json(grant_view(run), expanded=True)

    st.markdown("**Tool calls**")
    rows = calls_table(run)
    if rows:
        st.dataframe(rows, use_container_width=True, hide_index=True)
    else:
        st.write("No tool calls.")

    st.markdown("**Vehicle state: what changed**")
    diff = state_diff(run.before, run.after)
    if diff:
        st.dataframe(diff, use_container_width=True, hide_index=True)
    else:
        st.write("Nothing changed.")
    with st.expander("Full vehicle state before and after"):
        left, right = st.columns(2)
        left.json(run.before)
        right.json(run.after)


def show_results(model: str) -> None:
    st.divider()
    st.subheader("Evaluation results")
    found = results_markdown(model)
    if found is None:
        st.write(f"No results for `{model}` yet. Run `uv run python -m eval.run_eval --model {model}`.")
        return
    text, path = found
    st.caption(f"From {path.name}")
    st.markdown(text.replace("# Results", "#### Results", 1))


def main() -> None:
    st.set_page_config(page_title="MBUX authority layer", layout="wide")
    st.title("MBUX authority layer")
    st.caption("Requested · by the right person · in scope · verified")
    all_scenarios = scenarios()
    scenario, layer_on, model_kind, low_memory, answer = sidebar(all_scenarios)
    show_request(scenario)

    if st.sidebar.button("Run", type="primary", key="run"):
        model = make_model(model_kind, scenario.fake, low_memory or None)
        with st.spinner("Running..."):
            st.session_state["last"] = (scenario.id, asyncio.run(run_request(
                scenario.request, model, layer_on, answer, inject_review=scenario.inject_review)))

    last = st.session_state.get("last")
    if last and last[0] == scenario.id:
        show_run(scenario, last[1])
    else:
        st.write("Press **Run** in the sidebar.")
    show_results(model_kind)


main()
