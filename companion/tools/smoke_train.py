"""Smoke test of the training pipeline on fake dice (no real photos needed).

Draws 20 fake "die crops" (green disc with a gold number, 6 and 9 underlined
like on real dice) in random rotations, trains briefly, exports ONNX, loads it
with Recognizer and checks predictions on fresh fake crops.

  python tools/smoke_train.py
"""

from __future__ import annotations

import random
import subprocess
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from realdice.dataset import Dataset  # noqa: E402
from realdice.recognizer import CROP_SIZE, Recognizer  # noqa: E402


def fake_crop(value: int, rng: random.Random) -> np.ndarray:
    s = CROP_SIZE
    img = np.full((s, s, 3), (175, 190, 200), np.uint8)  # wood-ish
    c = s // 2 + rng.randint(-4, 4)
    cv2.circle(img, (c, c), int(s / 2.6), (60 + rng.randint(-10, 10), 130, 50), -1, cv2.LINE_AA)
    txt = str(value)
    scale = 0.9
    (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, scale, 2)
    layer = np.zeros_like(img)
    org = (c - tw // 2, c + th // 2)
    cv2.putText(layer, txt, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (40, 170, 220), 2, cv2.LINE_AA)
    if value in (6, 9):
        cv2.line(layer, (org[0], org[1] + 5), (org[0] + tw, org[1] + 5), (40, 170, 220), 2, cv2.LINE_AA)
    m = cv2.getRotationMatrix2D((c, c), rng.uniform(0, 360), 1.0)
    layer = cv2.warpAffine(layer, m, (s, s))
    mask = layer.any(axis=2)
    img[mask] = layer[mask]
    return cv2.GaussianBlur(img, (3, 3), 0)


def main() -> int:
    rng = random.Random(3)
    with tempfile.TemporaryDirectory() as tmp:
        data, model = Path(tmp) / "data", Path(tmp) / "model"
        ds = Dataset(data)
        for v in range(1, 21):
            for _ in range(8):
                ds.add(v, fake_crop(v, rng))
        r = subprocess.run(
            [sys.executable, str(ROOT / "train.py"), "--data", str(data), "--out", str(model), "--epochs", "30", "--views", "6"],
            cwd=ROOT,
        )
        if r.returncode != 0:
            print("train.py failed")
            return 1
        rec = Recognizer(model)
        if not rec.available:
            print("model not loaded")
            return 1
        tests = [(v, fake_crop(v, rng)) for v in range(1, 21) for _ in range(3)]
        hits = sum(rec.predict(crop)[0][0] == v for v, crop in tests)
        print(f"fake-dice accuracy: {hits}/{len(tests)}; example: {rec.predict(tests[0][1])}")
        return 0 if hits >= 0.8 * len(tests) else 1


if __name__ == "__main__":
    raise SystemExit(main())
