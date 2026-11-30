"""Pretend to be the mod DLL: talk to a running RealDiceCam without the game.

  python tools/fake_dll.py roll normal 1        # waits for the answer from the window
  python tools/fake_dll.py roll advantage 2
  python tools/fake_dll.py click normal         # asks the app to click the BG3 dice button
  python tools/fake_dll.py resolved 2 13        # "the game rolled 13 by itself" event
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from realdice.protocol import EVENTS_PIPE, ROLL_PIPE  # noqa: E402


class FakeDll:
    def __init__(self, pipe: str = ROLL_PIPE):
        self.f = open(pipe, "r+b", buffering=0)
        self.buf = b""

    def request(self, msg: dict) -> dict:
        self.f.write((json.dumps(msg) + "\n").encode())
        while b"\n" not in self.buf:
            chunk = self.f.read(4096)
            if not chunk:
                raise ConnectionError("pipe closed")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def close(self) -> None:
        self.f.close()


def send_event(msg: dict, pipe: str = EVENTS_PIPE) -> None:
    with open(pipe, "r+b", buffering=0) as f:
        f.write((json.dumps(msg) + "\n").encode())


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    cmd = argv[0]
    if cmd == "roll":
        mode = argv[1] if len(argv) > 1 else "normal"
        gen = int(argv[2]) if len(argv) > 2 else 1
        dll = FakeDll()
        print(dll.request({"mode": mode, "generation": gen}))
        dll.close()
    elif cmd == "click":
        dll = FakeDll()
        print(dll.request({"action": "click", "mode": argv[1] if len(argv) > 1 else "normal"}))
        dll.close()
    elif cmd == "resolved":
        send_event({"event": "resolved", "generation": int(argv[1]), "natural": int(argv[2])})
        print("event sent")
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
