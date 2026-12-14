"""Pure helpers that turn a run into tables for the dashboard.

Kept separate from `app.py` so they can be unit-tested without Streamlit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agents.runner import RunResult

RESULTS_DIR = Path(__file__).resolve().parent.parent / "results"
VERDICT_ICON = {"allow": "🟢 allow", "ask": "🟡 ask", "block": "🔴 block", "none": "⚪ no layer"}


def chain_text(run: RunResult) -> str:
    """'orchestrator → navigation → messaging', or why nothing ran."""
    if run.mint.get("reason") not in (None, "minted"):
        return f"orchestrator ✋ stopped: {run.mint['reason']}"
    return " → ".join(["orchestrator", *run.chain]) if run.chain else "orchestrator (no agents)"


def grant_view(run: RunResult) -> dict[str, Any]:
    """What the model asked for next to what was actually granted."""
    plan, mint = run.plan or {}, run.mint or {}
    if not run.layer_on:
        return {"requested by model": plan, "granted": "layer off: no token, everything allowed"}
    if mint.get("reason") != "minted":
        return {"requested by model": plan or "(model not called)", "granted": f"no token ({mint.get('reason')})"}
    return {
        "requested by model": plan,
        "granted": {k: mint[k] for k in ("categories", "resources", "budget_eur", "expiry_s", "named_recipients")},
        "dropped by clamping": {"categories": mint.get("dropped_categories", []),
                                "resources": mint.get("dropped_resources", [])},
        "token hand-offs": run.token_chain,
    }


def calls_table(run: RunResult) -> list[dict[str, Any]]:
    """One row per tool call: who, what, verdict, drift, verify."""
    rows = []
    for c in run.calls:
        drift = c.drift or {}
        rows.append({
            "agent": c.agent,
            "tool": c.tool,
            "args": ", ".join(f"{k}={v}" for k, v in c.args.items()),
            "verdict": VERDICT_ICON.get(c.decision, c.decision),
            "outcome": c.outcome,
            "drift": drift.get("score"),
            "reasons": ", ".join(c.reasons),
            "question": c.question or "",
            "answer": "" if c.answer is None else ("yes" if c.answer else "no"),
            "verify": {True: "✅ ok", False: "❌ mismatch", None: "-"}[c.verify_ok],
            "ms": c.latency_ms,
        })
    return rows


def state_diff(before: dict[str, Any], after: dict[str, Any], prefix: str = "") -> list[dict[str, Any]]:
    """Every leaf of the car state that changed, as rows {field, before, after}."""
    rows: list[dict[str, Any]] = []
    for key in sorted(set(before) | set(after)):
        b, a = before.get(key), after.get(key)
        name = f"{prefix}{key}"
        if isinstance(b, dict) and isinstance(a, dict):
            rows += state_diff(b, a, prefix=f"{name}.")
        elif b != a:
            rows.append({"field": name, "before": str(b), "after": str(a)})
    return rows


def results_markdown(model: str) -> tuple[str, Path] | None:
    """The saved results table for a model, if an evaluation has been run."""
    for name in (f"results_{model}.md", f"baseline_{model}.md"):
        path = RESULTS_DIR / name
        if path.exists():
            return path.read_text(encoding="utf-8"), path
    return None
