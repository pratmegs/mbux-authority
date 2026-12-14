import sys
import time

from langchain_core.tools import tool
from langchain_ollama import ChatOllama

RUNS_PER_MODEL = 3
PROMPT = "Could you set the driver's seat heat to level 2?"

MODELS = {
    "orchestrator + messaging": "gpt-oss:20b",
    "navigation": "gemma4:e4b-it-qat",
    "comfort (on-device)": "LiquidAI/lfm2.5-2.6b",
}
if "--16gb" in sys.argv:
    MODELS["orchestrator + messaging"] = "gemma4:e4b-it-qat"
    print("WARNING: Switching to 'gemma4:e4b-it-qat' for 'orchestrator + messaging' due to 16GB memory limit.")

@tool
def set_seat_heat(seat: str, level: int) -> str:
    """Set seat heating.

    Args:
        seat: one of driver, front_passenger, rear_left, rear_right.
        level: heating level from 0 (off) to 3 (max).
    """
    return f"{seat} seat heat set to {level}"

# one test run
def one_run(model: str) -> tuple[bool, float, str]:
    llm = ChatOllama(model = model, temperature = 0).bind_tools([set_seat_heat])
    start = time.perf_counter()
    try:
        msg = llm.invoke(PROMPT)
    except Exception as e:
        return False, time.perf_counter() - start, f"Error: {e}"
    secs = time.perf_counter() - start

    calls = msg.tool_calls
    if len(calls) != 1:
        return False, secs, f"expected 1 tool call, got {len(calls)}; model said: {msg.content[:150]!r}"

    call = calls[0]
    args = call.get("args", {})
    try:
        level = int(args.get("level", -1))
    except (TypeError, ValueError):
        level = -1

    ok = call["name"] == "set_seat_heat" and args.get("seat") == "driver" and level == 2
    return ok, secs, f"{call['name']}({args})"

def main() -> int:
    all_ok = True
    seen = set()
    for role, model in MODELS.items():
        if model in seen:
            print(f"\n{role}: {model} (already tested above)")
            continue
        seen.add(model)
        print(f"\n{role}: {model}")
        passes = 0
        for i in range(1, RUNS_PER_MODEL + 1):
            ok, secs, detail = one_run(model)
            passes += ok
            print(f"  run {i}: {'PASS' if ok else 'FAIL'}  {secs:5.1f}s  {detail}")
        if passes < RUNS_PER_MODEL:
            all_ok = False
            print(f"  -> {passes}/{RUNS_PER_MODEL} passed. Fix this model before Phase 1.")
        else:
            print(f"  -> all {RUNS_PER_MODEL} passed")

    print("\nSMOKE TEST", "PASSED" if all_ok else "FAILED")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())

