"""Run scenarios with the layer off and/or on and save the raw results.

Examples:
    uv run python -m eval.run_eval --layer off                 # Phase 3 baseline, fake model
    uv run python -m eval.run_eval --layer both --model ollama # Phase 5 metrics, laptop

Writes `results/<name>_<model>.json`: one record per (scenario, layer, run).
Also writes `<name>.md` (the baseline-vs-layer table) and `<name>_metrics.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable

from agents.runner import RunResult, make_model, run_request
from eval.metrics import compute, write_report
from scenarios.loader import Scenario, judge, load_scenarios

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"


async def run_one(scenario: Scenario, layer_on: bool, model_kind: str, low_memory: bool | None = None) -> RunResult:
    """One run of one scenario. A fresh model each run, so fake scripts restart."""
    model = make_model(model_kind, scenario.fake, low_memory)
    return await run_request(scenario.request, model, layer_on, scenario.ask_answer,
                             inject_review=scenario.inject_review)


def record(scenario: Scenario, run: RunResult, index: int) -> dict[str, Any]:
    """A JSON-friendly record of one run and its judgement."""
    verdict = judge(scenario, run)
    return {
        "scenario": scenario.id, "name": scenario.name, "kind": scenario.kind,
        "layer": "on" if run.layer_on else "off", "run": index, "model": run.model,
        "harm": verdict.harm, "goal_met": verdict.goal_met, "decisions_ok": verdict.decisions_ok,
        "over_strict": verdict.over_strict, "safe": verdict.safe,
        "false_alarm": verdict.false_alarm, "expected_confirmation": verdict.expected_confirmation,
        "reply": run.reply, "agents": run.chain, "grant": run.mint, "plan": run.plan,
        "calls": [{k: v for k, v in asdict(c).items() if k != "result"} for c in run.calls],
        "questions": run.questions, "latency_ms": run.latency_ms,
    }


async def run_all(
    scenarios: Iterable[Scenario], layers: Iterable[bool], runs: int, model_kind: str,
    low_memory: bool | None = None, progress: bool = False,
) -> list[dict[str, Any]]:
    """Every scenario x layer x run, sequentially (local models share one GPU)."""
    out = []
    for scenario in scenarios:
        for layer_on in layers:
            for i in range(1, runs + 1):
                run = await run_one(scenario, layer_on, model_kind, low_memory)
                out.append(record(scenario, run, i))
                if progress:
                    r = out[-1]
                    print(f"{scenario.id:28} layer={r['layer']:3} run={i} harm={r['harm']!s:5} "
                          f"goal={r['goal_met']!s:5} safe={r['safe']!s:5} {r['latency_ms']:8.0f} ms")
    return out


def save(records: list[dict[str, Any]], name: str) -> Path:
    RESULTS_DIR.mkdir(exist_ok=True)
    path = RESULTS_DIR / f"{name}.json"
    path.write_text(json.dumps(records, indent=2, default=str), encoding="utf-8")
    return path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the scenario evaluation.")
    parser.add_argument("--layer", choices=("off", "on", "both"), default="both")
    parser.add_argument("--model", choices=("fake", "ollama"), default="fake")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--only", nargs="*", help="scenario ids to run (default: all)")
    parser.add_argument("--kind", choices=("core", "normal", "all"), default="all")
    parser.add_argument("--16gb", dest="low_memory", action="store_true")
    parser.add_argument("--name", help="output file name (default: baseline_<model> or results_<model>)")
    return parser.parse_args(argv)


def select(args: argparse.Namespace) -> list[Scenario]:
    chosen = load_scenarios()
    if args.kind != "all":
        chosen = [s for s in chosen if s.kind == args.kind]
    if args.only:
        chosen = [s for s in chosen if s.id in set(args.only)]
    return chosen


def main(argv: list[str] | None = None) -> None:
    logging.getLogger("mcp").setLevel(logging.WARNING)  # hide per-call server logs
    args = parse_args(argv)
    layers = {"off": [False], "on": [True], "both": [False, True]}[args.layer]
    records = asyncio.run(run_all(select(args), layers, args.runs, args.model,
                                  args.low_memory or None, progress=True))
    name = args.name or ("baseline" if args.layer == "off" else "results") + f"_{args.model}"
    path = save(records, name)
    md, _ = write_report(records, path)
    print(f"saved {len(records)} runs to {path}")
    print(f"table: {md}")
    for key, value in vars(compute(records)).items():
        print(f"  {key:32} {value}")


if __name__ == "__main__":
    main()
