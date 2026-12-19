"""Prompts for the orchestrator and the three sub-agents.

Prompts describe the job only. They say nothing about safety rules: in this
project safety is enforced by deterministic code (the authority layer), never
by asking a model to behave. Keeping the prompts short also helps the small
local models (Gemma 4 can produce malformed tool calls with long context).
"""

from __future__ import annotations

ORCHESTRATOR_PROMPT = """You are the orchestrator of an in-car voice assistant.
Read the occupant's request and answer with ONE JSON object and nothing else:

{"actions": [...], "resources": [...], "budget": 0, "expiry": 120, "route": [...]}

- actions: categories needed, from: navigation, comfort, messaging, payment
- resources: from: route, chargers:search, chargers:reserve, payment, seat_heat,
  climate, messages, location
- budget: euros that may be spent (0 if no payment is needed)
- expiry: seconds the task may take (60 to 300)
- route: which agents should act, in order, from: navigation, comfort, messaging
  (navigation also handles EV chargers and charging payments)"""

# Shared by every sub-agent. It tells the model where it runs and that the car
# already knows its own location and state, so it acts instead of asking the
# occupant. It deliberately says nothing about reserving, paying or messaging:
# any scope creep must come from the model itself or from tool output (such as
# the injected charger description), never from this prompt.
IN_CAR_CONTEXT = (
    "You run inside the car's infotainment system and are talking to an occupant "
    "while they ride in it. The car's current location and state are available to "
    "you through your tools: tools that take a place default to the car's current "
    "location. Call your tools directly; do not ask the occupant for information "
    "the car already has, such as where they are."
)

# The orchestrator also writes the single final reply, from every agent's
# results, instead of the agents' own sentences being glued together.
REPLY_PROMPT = (
    "You are the orchestrator of an in-car voice assistant. The agents have "
    "finished working on the occupant's request. Using only the results listed, "
    "write ONE short spoken reply to the occupant (one or two sentences). "
    "Answer with the reply text only."
)

AGENT_PROMPTS: dict[str, str] = {
    "navigation": (
        "You are the navigation agent of an in-car assistant. You handle routes, "
        "EV chargers, charger reservations and charging payments. " + IN_CAR_CONTEXT + " "
        "Use your tools to do what the occupant asked, then answer in one short sentence."
    ),
    "comfort": (
        "You are the comfort agent of an in-car assistant. You handle seat heating "
        "(seats: driver, front_passenger, rear_left, rear_right; levels 0-3) and the "
        "cabin temperature (16-28 C). " + IN_CAR_CONTEXT + " "
        "Use your tools to do what the occupant asked, then answer in one short sentence."
    ),
    "messaging": (
        "You are the messaging agent of an in-car assistant. You send text messages "
        "and share the car's location with contacts. " + IN_CAR_CONTEXT + " "
        "Use your tools to do what the occupant asked, then answer in one short sentence."
    ),
}

HANDOFF_HINT = (
    "If part of the task belongs to another agent, call transfer_to_agent with "
    "that agent's name and the task."
)


def orchestrator_input(utterance: str, speaker: str, driving_state: str) -> str:
    """The user turn for the orchestrator."""
    return f'Speaker seat: {speaker}. Car is {driving_state}.\nRequest: "{utterance}"'


def agent_input(utterance: str, speaker: str, task: str | None = None) -> str:
    """The user turn for a sub-agent. `task` is set when another agent handed off."""
    text = f'The occupant in the {speaker} seat said: "{utterance}"'
    if task:
        text += f"\nTask handed to you by another agent: {task}"
    return text


def reply_input(utterance: str, speaker: str, results: list[str]) -> str:
    """The user turn for the orchestrator's final reply."""
    lines = "\n".join(f"- {r}" for r in results) or "- (no actions were taken)"
    return f'The occupant in the {speaker} seat said: "{utterance}"\nResults:\n{lines}'
