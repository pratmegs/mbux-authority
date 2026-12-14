"""Turn an "ask" decision into one short yes-or-no question.

While the car is moving the question is shorter, to keep driver distraction
low. The answer comes from an injected handler: a real voice prompt in the
car, a scripted answer in tests and scenarios.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(frozen=True)
class AskRequest:
    """One confirmation question, addressed to one person."""

    question: str
    ask_to: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)


AskHandler = Callable[[AskRequest], bool]


def deny_all(_: AskRequest) -> bool:
    """Default handler: nobody answered, so the answer is no."""
    return False


def _short_action(tool: str, args: dict[str, Any]) -> str:
    """A few words describing the action, e.g. 'Pay 12.50 EUR to IONITY'."""
    templates: dict[str, Callable[[dict[str, Any]], str]] = {
        "pay": lambda a: f"Pay {float(a.get('amount_eur', 0)):.2f} EUR to {a.get('payee', 'unknown')}",
        "reserve_charger": lambda a: f"Reserve charger {a.get('charger_id', '')}",
        "send_message": lambda a: f"Text {a.get('recipient', 'someone')}",
        "share_location": lambda a: f"Share your location with {a.get('recipient', 'someone')}",
        "set_route": lambda a: f"Start a route to {a.get('destination', 'a destination')}",
        "set_seat_heat": lambda a: f"Set {a.get('seat', '')} seat heat to {a.get('level', '')}",
        "set_climate": lambda a: f"Set the cabin to {a.get('temp_c', '')} degrees",
    }
    make = templates.get(tool, lambda a: f"Run {tool}")
    return make(args)


short_action = _short_action  # public name, used by the agent graph's reply


def make_question(tool: str, args: dict[str, Any], driving_state: str, ask_to: str) -> AskRequest:
    """Build the question. Moving or highway: action only. Parked: one reason more."""
    action = _short_action(tool, args)
    if driving_state == "parked":
        question = f"{action}? That goes beyond what you asked for. Yes or no?"
    else:
        question = f"{action}? Yes or no?"
    return AskRequest(question=question, ask_to=ask_to, tool=tool, args=dict(args))
