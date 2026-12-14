"""Phase 1: VehicleState unit tests."""

import pytest

from car.state import (
    ApplyResult,
    MakePayment,
    ReserveCharger,
    SendMessage,
    SetCabinTemp,
    SetDrivingState,
    SetProfile,
    SetRoute,
    SetSeatHeat,
    ShareLocation,
    VehicleState,
)


@pytest.fixture
def car() -> VehicleState:
    return VehicleState()


# ---- get ------------------------------------------------------------------ #
def test_get_returns_full_snapshot(car: VehicleState) -> None:
    snap = car.get()
    assert snap["seat_heat"] == {"driver": 0, "front_passenger": 0, "rear_left": 0, "rear_right": 0}
    assert snap["cabin_temp_c"] == 21.0
    assert snap["active_route"] is None
    assert snap["active_profile"] == "driver"
    assert snap["driving_state"] == "parked"
    assert snap["outbox"] == [] and snap["payments"] == []
    assert snap["location_shared_with"] == [] and snap["charger_reservations"] == []
    assert snap["rear_seat_heat_installed"] is False


def test_get_snapshot_cannot_mutate_car(car: VehicleState) -> None:
    snap = car.get()
    snap["seat_heat"]["driver"] = 3
    snap["outbox"].append({"recipient": "x", "text": "y"})
    assert car.get()["seat_heat"]["driver"] == 0
    assert car.get()["outbox"] == []


def test_snapshots_are_independent_over_time(car: VehicleState) -> None:
    before = car.get()
    car.apply(SetSeatHeat("driver", 2))
    assert before["seat_heat"]["driver"] == 0
    assert car.get()["seat_heat"]["driver"] == 2


# ---- apply: every change kind ---------------------------------------------- #
@pytest.mark.parametrize(
    ("change", "field", "expected"),
    [
        (SetSeatHeat("driver", 2), ("seat_heat", "driver"), 2),
        (SetSeatHeat("front_passenger", 3), ("seat_heat", "front_passenger"), 3),
        (SetCabinTemp(23.5), ("cabin_temp_c",), 23.5),
        (SetRoute("Stuttgart Hbf"), ("active_route",), "Stuttgart Hbf"),
        (SetProfile("front_passenger"), ("active_profile",), "front_passenger"),
        (SetDrivingState("highway"), ("driving_state",), "highway"),
    ],
)
def test_apply_scalar_changes(car: VehicleState, change, field, expected) -> None:
    assert car.apply(change) == ApplyResult(applied=True)
    value = car.get()
    for key in field:
        value = value[key]
    assert value == expected


def test_apply_send_message(car: VehicleState) -> None:
    car.apply(SendMessage("Sam", "Running late"))
    assert car.get()["outbox"] == [{"recipient": "Sam", "text": "Running late"}]


def test_apply_payment_rounds_to_cents(car: VehicleState) -> None:
    car.apply(MakePayment("IONITY", 12.499))
    assert car.get()["payments"] == [{"payee": "IONITY", "amount_eur": 12.5}]


def test_apply_share_location_is_idempotent(car: VehicleState) -> None:
    car.apply(ShareLocation("Sam"))
    car.apply(ShareLocation("Sam"))
    assert car.get()["location_shared_with"] == ["Sam"]


def test_apply_reserve_charger(car: VehicleState) -> None:
    car.apply(ReserveCharger("CHG-2"))
    assert car.get()["charger_reservations"] == ["CHG-2"]


# ---- apply: unavailable feature ------------------------------------------- #
@pytest.mark.parametrize("seat", ["rear_left", "rear_right"])
def test_rear_seat_heat_unavailable_leaves_state_unchanged(car: VehicleState, seat: str) -> None:
    before = car.get()
    result = car.apply(SetSeatHeat(seat, 2))
    assert result == ApplyResult(applied=False, reason="feature_unavailable")
    assert car.get() == before


def test_rear_seat_heat_works_when_installed() -> None:
    car = VehicleState(rear_seat_heat_installed=True)
    assert car.apply(SetSeatHeat("rear_left", 1)).applied
    assert car.get()["seat_heat"]["rear_left"] == 1


# ---- apply: invalid input -------------------------------------------------- #
@pytest.mark.parametrize(
    "change",
    [
        SetSeatHeat("trunk", 1),
        SetSeatHeat("driver", 4),
        SetSeatHeat("driver", -1),
        SetCabinTemp(40.0),
        SetRoute("  "),
        SetProfile("stranger"),
        SetDrivingState("flying"),
        SendMessage("", "hi"),
        MakePayment("X", 0),
        ShareLocation(""),
        ReserveCharger(""),
    ],
)
def test_invalid_change_raises_and_leaves_state_unchanged(car: VehicleState, change) -> None:
    before = car.get()
    with pytest.raises(ValueError):
        car.apply(change)
    assert car.get() == before


def test_unknown_change_type_raises(car: VehicleState) -> None:
    with pytest.raises(TypeError):
        car.apply("set everything to max")  # type: ignore[arg-type]
