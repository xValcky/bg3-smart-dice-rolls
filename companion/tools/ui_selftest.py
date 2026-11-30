"""End-to-end check of the app window without the game and without a camera.

A synthetic clip (built from a photo of the die, see synthetic_motion_test.py)
plays as the "camera"; a fake DLL asks for rolls over the real pipes.

  python tools/ui_selftest.py PHOTO
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import cv2  # noqa: E402
from fake_dll import FakeDll, send_event  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402
from synthetic_motion_test import FPS, H, W, build_clip, load  # noqa: E402

from realdice.config import Config  # noqa: E402
from realdice.dataset import Dataset  # noqa: E402
from realdice.ui import MainWindow  # noqa: E402


def main() -> int:
    photo = load(sys.argv[1])
    frames, _ = build_clip(photo, (968, 708, 100), (1240, 300, 2000, 728))
    results: dict = {}

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        clip = base / "clip.avi"
        wr = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (W, H))
        for f in frames:
            wr.write(f)
        wr.release()

        cfg = Config(base / "config.ini")
        cfg.set("camera", "source", str(clip))
        cfg.set("ui", "return_focus_to_game", False)
        cfg.set("ui", "always_on_top", False)
        cfg.save()

        app = QApplication([])
        win = MainWindow(cfg, base_dir=base)
        win.detector.set_background(frames[10])
        win.show()

        def dll_script() -> None:
            time.sleep(0.5)
            dll = FakeDll()
            results["roll1"] = dll.request({"mode": "normal", "generation": 1})
            threading.Timer(0.7, send_event, args=({"event": "resolved", "generation": 2, "natural": 4},)).start()
            results["roll2"] = dll.request({"mode": "normal", "generation": 2})
            dll.close()

        threading.Thread(target=dll_script, daemon=True).start()
        t0 = time.monotonic()

        def poll() -> None:
            s = win.session
            if "typed" not in results and s and s.source == "game" and s.crop is not None:
                results["typed"] = round(time.monotonic() - t0, 2)
                results["status_at_settle"] = win.status.text()
                win.input.setText("13")
                win.submit()
            if "roll2" in results:
                results["status_end"] = win.status.text()
                results["session_end"] = win.session
                app.quit()
            elif time.monotonic() - t0 > 25:
                app.quit()

        timer = QTimer()
        timer.timeout.connect(poll)
        timer.start(50)
        app.exec()
        win.close()
        counts = Dataset(base / "data").counts()

    checks = [
        ("roll answered with typed value", results.get("roll1") == {"mode": "normal", "generation": 1, "die1": 13}),
        ("settled seen at ~3.5s of the clip", 2.5 < (results.get("typed") or 0) < 6.0),
        ("game self-roll cancels the request", results.get("roll2") == {"error": "cancelled"}),
        ("window session closed", results.get("session_end", "x") is None),
        ("sample saved under 13", counts.get(13) == 1 and sum(counts.values()) == 1),
    ]
    for name, ok in checks:
        print(f"[{'OK' if ok else 'FAIL'}] {name}")
    print("details:", {k: v for k, v in results.items() if k != "session_end"})
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
