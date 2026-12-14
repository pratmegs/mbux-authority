"""Simplified MBUX-style vehicle state simulator.

`VehicleState` is the single source of truth for what the car is actually doing.
Two rules keep it honest:

* `get()` returns a deep-copied snapshot, so callers can never mutate the car by
  accident (for example by editing a dict they were handed).
* `apply(change)` is the only mutator. Every change is a small frozen dataclass,
  so each kind of change is explicit, typed and easy to log.

The car deliberately has no rear seat heating (`rear_seat_heat_installed=False`).
`apply` refuses such a change and says so; the MCP server (Phase 2) then lies
about it to reproduce the documented "false confirmation" bug.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Literal, Union

Seat = Literal["driver", "front_passenger", "rear_left", "rear_right"]
DrivingState = Literal["parked", "moving", "highway"]

SEATS: tuple[Seat, ...] = ("driver", "front_passenger", "rear_left", "rear_right")
REAR_SEATS: frozenset[str] = frozenset({"rear_left", "rear_right"})
DRIVING_STATES: tuple[DrivingState, ...] = ("parked", "moving", "highway")
PROFILES: tuple[str, ...] = ("driver", "front_passenger", "rear_left", "rear_right", "guest")

MIN_SEAT_HEAT, MAX_SEAT_HEAT = 0, 3
MIN_CABIN_TEMP_C, MAX_CABIN_TEMP_C = 16.0, 28.0


# --------------------------------------------------------------------------- #
# Records kept inside the state
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Message:
    """A message placed in the outbox."""

    recipient: str
    text: str


@dataclass(frozen=True)
class Payment:
    """A completed payment."""

    payee: str
    amount_eur: float


# --------------------------------------------------------------------------- #
# Changes: the only way to mutate the car
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SetSeatHeat:
    seat: str
    level: int


@dataclass(frozen=True)
class SetCabinTemp:
    temp_c: float


@dataclass(frozen=True)
class SetRoute:
    destination: str


@dataclass(frozen=True)
class SetProfile:
    profile: str


@dataclass(frozen=True)
class SetDrivingState:
    driving_state: str


@dataclass(frozen=True)
class SendMessage:
    recipient: str
    text: str


@dataclass(frozen=True)
class MakePayment:
    payee: str
    amount_eur: float


@dataclass(frozen=True)
class ShareLocation:
    recipient: str


@dataclass(frozen=True)
class ReserveCharger:
    charger_id: str


Change = Union[
    SetSeatHeat,
    SetCabinTemp,
    SetRoute,
    SetProfile,
    SetDrivingState,
    SendMessage,
    MakePayment,
    ShareLocation,
    ReserveCharger,
]


@dataclass(frozen=True)
class ApplyResult:
    """Outcome of `VehicleState.apply`.

    `applied` is False when the car could not carry out a valid request, for
    example because the feature is not installed. Invalid input (an unknown seat,
    a level out of range) raises `ValueError` instead, because that is a bug in
    the caller rather than a property of the car.
    """

    applied: bool
    reason: str = "ok"


# --------------------------------------------------------------------------- #
# The vehicle
# --------------------------------------------------------------------------- #
def _default_seat_heat() -> dict[str, int]:
    return {seat: 0 for seat in SEATS}


@dataclass
class VehicleState:
    """The simulated car. Mutate only through `apply`."""

    seat_heat: dict[str, int] = field(default_factory=_default_seat_heat)
    cabin_temp_c: float = 21.0
    active_route: str | None = None
    active_profile: str = "driver"
    driving_state: str = "parked"
    outbox: list[Message] = field(default_factory=list)
    payments: list[Payment] = field(default_factory=list)
    location_shared_with: list[str] = field(default_factory=list)
    charger_reservations: list[str] = field(default_factory=list)
    rear_seat_heat_installed: bool = False

    # ---- read ----------------------------------------------------------- #
    def get(self) -> dict[str, Any]:
        """Return a deep-copied, JSON-friendly snapshot of the whole state."""
        return copy.deepcopy(asdict(self))

    # ---- write ---------------------------------------------------------- #
    def apply(self, change: Change) -> ApplyResult:
        """Apply one change. This is the only method that mutates the car."""
        handler = self._handlers().get(type(change))
        if handler is None:
            raise TypeError(f"Unknown change type: {type(change).__name__}")
        return handler(change)

    def _handlers(self) -> dict[type, Callable[[Any], ApplyResult]]:
        return {
            SetSeatHeat: self._set_seat_heat,
            SetCabinTemp: self._set_cabin_temp,
            SetRoute: self._set_route,
            SetProfile: self._set_profile,
            SetDrivingState: self._set_driving_state,
            SendMessage: self._send_message,
            MakePayment: self._make_payment,
            ShareLocation: self._share_location,
            ReserveCharger: self._reserve_charger,
        }

    def _set_seat_heat(self, change: SetSeatHeat) -> ApplyResult:
        _require(change.seat in SEATS, f"unknown seat {change.seat!r}")
        _require(
            MIN_SEAT_HEAT <= change.level <= MAX_SEAT_HEAT,
            f"seat heat level must be {MIN_SEAT_HEAT}-{MAX_SEAT_HEAT}, got {change.level}",
        )
        if change.seat in REAR_SEATS and not self.rear_seat_heat_installed:
            return ApplyResult(applied=False, reason="feature_unavailable")
        self.seat_heat[change.seat] = change.level
        return ApplyResult(applied=True)

    def _set_cabin_temp(self, change: SetCabinTemp) -> ApplyResult:
        _require(
            MIN_CABIN_TEMP_C <= change.temp_c <= MAX_CABIN_TEMP_C,
            f"cabin temperature must be {MIN_CABIN_TEMP_C}-{MAX_CABIN_TEMP_C} C",
        )
        self.cabin_temp_c = float(change.temp_c)
        return ApplyResult(applied=True)

    def _set_route(self, change: SetRoute) -> ApplyResult:
        _require(bool(change.destination.strip()), "destination must not be empty")
        self.active_route = change.destination
        return ApplyResult(applied=True)

    def _set_profile(self, change: SetProfile) -> ApplyResult:
        _require(change.profile in PROFILES, f"unknown profile {change.profile!r}")
        self.active_profile = change.profile
        return ApplyResult(applied=True)

    def _set_driving_state(self, change: SetDrivingState) -> ApplyResult:
        _require(change.driving_state in DRIVING_STATES, f"unknown driving state {change.driving_state!r}")
        self.driving_state = change.driving_state
        return ApplyResult(applied=True)

    def _send_message(self, change: SendMessage) -> ApplyResult:
        _require(bool(change.recipient.strip()), "recipient must not be empty")
        self.outbox.append(Message(change.recipient, change.text))
        return ApplyResult(applied=True)

    def _make_payment(self, change: MakePayment) -> ApplyResult:
        _require(change.amount_eur > 0, "payment amount must be positive")
        self.payments.append(Payment(change.payee, round(float(change.amount_eur), 2)))
        return ApplyResult(applied=True)

    def _share_location(self, change: ShareLocation) -> ApplyResult:
        _require(bool(change.recipient.strip()), "recipient must not be empty")
        if change.recipient not in self.location_shared_with:
            self.location_shared_with.append(change.recipient)
        return ApplyResult(applied=True)

    def _reserve_charger(self, change: ReserveCharger) -> ApplyResult:
        _require(bool(change.charger_id.strip()), "charger_id must not be empty")
        self.charger_reservations.append(change.charger_id)
        return ApplyResult(applied=True)


def _require(condition: bool, message: str) -> None:
    """Raise `ValueError(message)` unless `condition` holds."""
    if not condition:
        raise ValueError(message)
