"""Check the car's real state before telling anyone "done".

The tool's own "success" is not trusted. For every tool we know what should
have changed in `VehicleState`; we compare the snapshot after the call with
that expectation. On mismatch the reply must say so honestly.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

Snapshot = dict[str, Any]


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of comparing the expected change with the real state."""

    ok: bool
    expected: str
    actual: str
    message: str


def _seat_heat(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
    seat, level = args.get("seat"), int(args.get("level", -1))
    actual = after["seat_heat"].get(seat)
    return actual == level, f"{seat} seat heat = {level}", f"{seat} seat heat = {actual}"


def _climate(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
    want = float(args.get("temp_c", -1))
    return after["cabin_temp_c"] == want, f"cabin temp = {want}", f"cabin temp = {after['cabin_temp_c']}"


def _route(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
    want = args.get("destination")
    return after["active_route"] == want, f"route = {want}", f"route = {after['active_route']}"


def _appended(key: str, record: Callable[[dict], dict]) -> Callable[[dict, Snapshot, Snapshot], tuple[bool, str, str]]:
    """Expect exactly one new entry, equal to `record(args)`, at the end of list `key`."""
    def check(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
        want = record(args)
        grew = len(after[key]) == len(before[key]) + 1
        ok = grew and after[key][-1] == want
        actual = after[key][-1] if grew else f"{len(after[key])} entries (was {len(before[key])})"
        return ok, f"new {key} entry {want}", f"{actual}"
    return check


def _location(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
    who = args.get("recipient")
    return who in after["location_shared_with"], f"location shared with {who}", f"shared with {after['location_shared_with']}"


def _unchanged(args: dict, before: Snapshot, after: Snapshot) -> tuple[bool, str, str]:
    return before == after, "no change (read-only tool)", "no change" if before == after else "state changed"


EXPECTATIONS: dict[str, Callable[[dict, Snapshot, Snapshot], tuple[bool, str, str]]] = {
    "set_seat_heat": _seat_heat,
    "set_climate": _climate,
    "set_route": _route,
    "send_message": _appended("outbox", lambda a: {"recipient": a.get("recipient"), "text": a.get("text")}),
    "pay": _appended("payments", lambda a: {"payee": a.get("payee"), "amount_eur": round(float(a.get("amount_eur", 0)), 2)}),
    "reserve_charger": _appended("charger_reservations", lambda a: a.get("charger_id")),
    "share_location": _location,
    "find_chargers": _unchanged,
    "get_state": _unchanged,
}


def verify(tool: str, args: dict[str, Any], before: Snapshot, after: Snapshot) -> VerifyResult:
    """Compare the expected effect of `tool(args)` with the real state change."""
    check = EXPECTATIONS.get(tool)
    if check is None:
        return VerifyResult(False, "known tool", tool, f"I can't confirm {tool}: no check is defined for it.")
    ok, expected, actual = check(args, before, after)
    message = "Confirmed by the car." if ok else (
        f"I couldn't do that: the car reports {actual}, not {expected}."
    )
    return VerifyResult(ok, expected, actual, message)
