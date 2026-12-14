"""Evaluate the car's standing Cedar policies (`authority/policies.cedar`).

Cedar answers allow or deny. The brief needs three outcomes, so we evaluate
twice: unconfirmed, then as if the right person had said "yes".

* allowed unconfirmed            -> allow
* denied, allowed when confirmed -> ask
* denied both times              -> block
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cedarpy

from authority.decision import Decision

POLICY_FILE = Path(__file__).with_name("policies.cedar")


@dataclass(frozen=True)
class CedarCall:
    """Everything Cedar needs to know about one tool call."""

    tool: str
    category: str
    speaker_seat: str
    driving_state: str
    irreversible: bool
    named_recipients: frozenset[str]
    target_seat: str | None = None
    recipient: str | None = None


@dataclass(frozen=True)
class CedarResult:
    """Three-way outcome plus the ids of the policies that denied."""

    decision: Decision
    denied_by: tuple[str, ...]
    ask_to: str


def ask_target(call: CedarCall) -> str:
    """Who must confirm: the driver for payments, otherwise the speaker."""
    return "driver" if call.category == "payment" else call.speaker_seat


class PolicyEngine:
    """Loads the Cedar policy set once and evaluates calls against it."""

    def __init__(self, policies: str | None = None) -> None:
        self._policies = policies if policies is not None else POLICY_FILE.read_text()
        self._ids = _policy_ids(self._policies)

    def evaluate(self, call: CedarCall, confirmed: bool = False) -> CedarResult:
        """Return allow, ask or block for `call`.

        With `confirmed=True` the call is evaluated as already confirmed by the
        right person, so the result is only ever allow or block.
        """
        target = ask_target(call)
        first_ok, first_denied = self._is_authorized(call, confirmed=confirmed, confirmed_by=target)
        if first_ok:
            return CedarResult(Decision.ALLOW, (), target)
        if confirmed:
            return CedarResult(Decision.BLOCK, first_denied, target)
        second_ok, second_denied = self._is_authorized(call, confirmed=True, confirmed_by=target)
        if second_ok:
            return CedarResult(Decision.ASK, first_denied, target)
        return CedarResult(Decision.BLOCK, second_denied, target)

    def _is_authorized(self, call: CedarCall, confirmed: bool, confirmed_by: str) -> tuple[bool, tuple[str, ...]]:
        request = {
            "principal": f'Occupant::"{call.speaker_seat}"',
            "action": f'Action::"{call.tool}"',
            "resource": 'Car::"vehicle"',
            "context": _context(call, confirmed, confirmed_by),
        }
        result = cedarpy.is_authorized(request, self._policies, [])
        if result.diagnostics.errors:
            raise RuntimeError(f"Cedar evaluation error: {result.diagnostics.errors}")
        denied = tuple(self._ids.get(r, r) for r in result.diagnostics.reasons) if not result.allowed else ()
        return result.allowed, denied


def _context(call: CedarCall, confirmed: bool, confirmed_by: str) -> dict[str, Any]:
    """Build the Cedar context record; optional keys are omitted when absent."""
    ctx: dict[str, Any] = {
        "category": call.category,
        "speaker_seat": call.speaker_seat,
        "driving_state": call.driving_state,
        "irreversible": call.irreversible,
        "confirmed": confirmed,
        "confirmed_by": confirmed_by if confirmed else "",
        "named_recipients": sorted(call.named_recipients),
    }
    if call.target_seat is not None:
        ctx["target_seat"] = call.target_seat
    if call.recipient is not None:
        ctx["recipient"] = call.recipient.lower()
    return ctx


def _policy_ids(policies: str) -> dict[str, str]:
    """Map Cedar's positional ids (policy0, policy1, ...) to our @id names.

    Uses Cedar's own JSON form of the policy set, so the mapping cannot drift
    from how Cedar parsed the file.
    """
    parsed = json.loads(cedarpy.policies_to_json_str(policies))
    return {
        pid: body.get("annotations", {}).get("id", pid)
        for pid, body in parsed["staticPolicies"].items()
    }
