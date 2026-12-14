"""Phase 4: verify (real state vs expected change) and the SQLite audit log."""

from authority.audit import AuditLog, AuditRecord
from authority.verify import verify
from car.state import SetSeatHeat, VehicleState


def test_verify_passes_when_state_changed() -> None:
    car = VehicleState()
    before = car.get()
    car.apply(SetSeatHeat("driver", 2))
    assert verify("set_seat_heat", {"seat": "driver", "level": 2}, before, car.get()).ok


def test_verify_fails_honestly_when_nothing_changed() -> None:
    car = VehicleState()
    before = car.get()
    car.apply(SetSeatHeat("rear_left", 2))  # not installed: no change
    result = verify("set_seat_heat", {"seat": "rear_left", "level": 2}, before, car.get())
    assert not result.ok
    assert "rear_left seat heat = 0" in result.message


def test_verify_read_only_tool_must_not_change_state() -> None:
    car = VehicleState()
    before = car.get()
    assert verify("find_chargers", {}, before, car.get()).ok
    car.apply(SetSeatHeat("driver", 1))
    assert not verify("find_chargers", {}, before, car.get()).ok


def test_verify_append_tools() -> None:
    before = VehicleState().get()
    after = VehicleState().get()
    after["payments"].append({"payee": "IONITY", "amount_eur": 12.5})
    assert verify("pay", {"payee": "IONITY", "amount_eur": 12.5}, before, after).ok
    assert not verify("pay", {"payee": "IONITY", "amount_eur": 99}, before, after).ok
    assert not verify("send_message", {"recipient": "Sam", "text": "hi"}, before, after).ok


def test_unknown_tool_is_never_confirmed() -> None:
    snap = VehicleState().get()
    assert not verify("self_destruct", {}, snap, snap).ok


def test_audit_round_trip() -> None:
    log = AuditLog(":memory:")
    log.record(AuditRecord(tool="pay", args={"amount_eur": 5}, decision="ask", outcome="declined",
                           reasons=("outside_grant",), drift={"score": 0.65}, in_grant=False,
                           question="Pay 5.00 EUR?", answer=False))
    (row,) = log.rows()
    assert row["tool"] == "pay" and row["outcome"] == "declined"
    assert row["args"] == {"amount_eur": 5}
    assert row["reasons"] == ["outside_grant"]
    assert row["drift"] == {"score": 0.65}
    assert row["answer"] == 0
