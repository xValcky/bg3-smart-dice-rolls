"""Self-test of the pipe protocol: real servers + a fake DLL client, no UI, no game.

  python tools/protocol_selftest.py
"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fake_dll import FakeDll, send_event  # noqa: E402

from realdice.servers import EventsServer, PendingRoll, RollServer  # noqa: E402

ROLL = r"\\.\pipe\RealDiceRoll-selftest"
EVENTS = r"\\.\pipe\RealDiceEvents-selftest"

# what the "UI" answers for each generation
PLAN = {
    1: ("dice", [17]),
    2: ("dice", [5, 12]),
    3: ("electronic", None),
    4: ("wait", None),  # nobody answers; the game resolves it -> cancelled
    6: ("dice", [20]),
}

clicks: list[str] = []


def on_request(p: PendingRoll) -> None:
    kind, values = PLAN.get(p.generation, ("wait", None))

    def answer() -> None:
        time.sleep(0.1)
        if kind == "dice":
            p.resolve_dice(values)
        elif kind == "electronic":
            p.resolve_electronic()

    threading.Thread(target=answer, daemon=True).start()


def main() -> int:
    roll = RollServer(on_request, clicks.append, pipe_name=ROLL)
    events = EventsServer(lambda gen, nat: roll.cancel_generation(gen), pipe_name=EVENTS)
    roll.start()
    events.start()
    time.sleep(0.3)

    failures = 0

    def check(name: str, got, expected) -> None:
        nonlocal failures
        ok = got == expected
        failures += not ok
        print(f"[{'OK' if ok else 'FAIL'}] {name}: {got}" + ("" if ok else f" (expected {expected})"))

    dll = FakeDll(ROLL)
    check("normal", dll.request({"mode": "normal", "generation": 1}),
          {"mode": "normal", "generation": 1, "die1": 17})
    check("advantage", dll.request({"mode": "advantage", "generation": 2}),
          {"mode": "advantage", "generation": 2, "die1": 5, "die2": 12})
    check("electronic", dll.request({"mode": "normal", "generation": 3}),
          {"mode": "normal", "generation": 3, "electronic": True})
    check("click", dll.request({"action": "click", "mode": "disadvantage"}), {"ok": True})
    check("click handler", clicks, ["disadvantage"])

    # game resolves gen 4 while we wait for the dice
    threading.Timer(0.5, send_event, args=({"event": "resolved", "generation": 4, "natural": 9}, EVENTS)).start()
    t0 = time.monotonic()
    check("cancel by event", dll.request({"mode": "normal", "generation": 4}), {"error": "cancelled"})
    check("cancel latency < 2s", time.monotonic() - t0 < 2.0, True)

    # event arrives before the request
    send_event({"event": "resolved", "generation": 5, "natural": 3}, EVENTS)
    time.sleep(0.2)
    check("event before request", dll.request({"mode": "normal", "generation": 5}), {"error": "cancelled"})
    dll.close()

    # reconnect (game restarted): resolved generations are forgotten
    time.sleep(0.2)
    dll = FakeDll(ROLL)
    PLAN[5] = ("dice", [7])
    check("after reconnect", dll.request({"mode": "normal", "generation": 5}),
          {"mode": "normal", "generation": 5, "die1": 7})
    dll.close()

    roll.stop()
    events.stop()
    print("ALL OK" if failures == 0 else f"{failures} FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
