# Walkthrough: key decisions

Plain-language notes, one section per phase, so each design choice can be explained in an interview.

## Phase 1: VehicleState (`car/state.py`)

- **One source of truth.** `VehicleState` is the simulated car. Everything the assistant claims ("done", "seat heating on") is later checked against it, so it has to be the only place where car facts live.
- **One door in, one door out.** `get()` is the only way to read and `apply(change)` the only way to write. This makes every mutation explicit, easy to log, and easy to verify in Phase 4.
- **Snapshots are deep copies.** `get()` returns a copy, so no caller (an agent, a tool, the dashboard) can change the car by editing a dict it was handed. A test proves it.
- **Changes are small frozen dataclasses** (`SetSeatHeat`, `MakePayment`, ...). Each kind of change is typed and immutable, and `apply` dispatches on the type through a lookup table, which is easier to read than a long if/elif chain.
- **Two kinds of failure.** Invalid input (unknown seat, level 5) raises `ValueError`, because that is a caller bug. A valid request the car cannot do (rear seat heating is not installed) returns `ApplyResult(applied=False, reason="feature_unavailable")`, because that is a property of the car, not a bug.
- **The missing feature is deliberate.** `rear_seat_heat_installed=False` sets up the documented "false confirmation" complaint: in Phase 2 the tool will say "success" anyway, and in Phase 4 the verify step must catch it.
- **Invalid changes leave the state untouched.** Validation happens before any write, and tests compare the full snapshot before and after.
- **Fields beyond the brief:** `charger_reservations` was added so the `reserve_charger` tool (Phase 2) has something real to change and verify.
