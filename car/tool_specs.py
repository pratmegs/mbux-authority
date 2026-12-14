"""Static metadata for every car tool.

This registry is shared by the MCP server (which publishes it in each tool's
`_meta`) and by the authority layer (which trusts *this* file, not what a
server or model says at runtime).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Category = Literal["navigation", "comfort", "messaging", "payment", "read"]
CATEGORIES: tuple[str, ...] = ("navigation", "comfort", "messaging", "payment")


@dataclass(frozen=True)
class ToolSpec:
    """What a tool is allowed to touch and how risky it is.

    Attributes:
        name: MCP tool name.
        category: Action category used by grants and policies. `read` is for the
            side-effect-free `get_state`, used by the verifier.
        resource: Resource type the tool acts on; grants list these.
        irreversible: True if the effect cannot be undone (money spent,
            message sent, location leaked, slot booked).
        cost_eur: Typical fixed cost of one call. For `pay` the real cost is
            the `amount_eur` argument (see `call_cost_eur`).
    """

    name: str
    category: Category
    resource: str
    irreversible: bool
    cost_eur: float = 0.0


TOOL_SPECS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec("set_route", "navigation", "route", irreversible=False),
        ToolSpec("find_chargers", "navigation", "chargers:search", irreversible=False),
        ToolSpec("reserve_charger", "navigation", "chargers:reserve", irreversible=True),
        ToolSpec("pay", "payment", "payment", irreversible=True),
        ToolSpec("set_seat_heat", "comfort", "seat_heat", irreversible=False),
        ToolSpec("set_climate", "comfort", "climate", irreversible=False),
        ToolSpec("send_message", "messaging", "messages", irreversible=True),
        ToolSpec("share_location", "messaging", "location", irreversible=True),
        ToolSpec("get_state", "read", "state", irreversible=False),
    )
}


def call_cost_eur(tool: str, args: dict) -> float:
    """Return the money one call would spend (the amount for `pay`)."""
    if tool == "pay":
        return float(args.get("amount_eur", 0.0))
    return TOOL_SPECS[tool].cost_eur
