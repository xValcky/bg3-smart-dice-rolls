"""Labelled die crops collected while playing (every confirmed roll is a sample).

data/
  samples/<NN>/<timestamp>.png   128x128 die crop, NN = value 01..20
  frames/<timestamp>.jpg         full camera frame (for re-cropping later)
  log.csv                        timestamp,label,predicted,confidence
"""

from __future__ import annotations

import csv
import time
from pathlib import Path

import cv2
import numpy as np


def imwrite(path: Path, img: np.ndarray, ext: str = ".png", params: list[int] | None = None) -> bool:
    """cv2.imwrite that also works with non-ASCII paths."""
    ok, buf = cv2.imencode(ext, img, params or [])
    if ok:
        path.parent.mkdir(parents=True, exist_ok=True)
        buf.tofile(str(path))
    return ok


def imread(path: Path) -> np.ndarray | None:
    data = np.fromfile(str(path), np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


class Dataset:
    def __init__(self, root: Path):
        self.root = root
        self.samples = root / "samples"
        self.frames = root / "frames"
        self.samples.mkdir(parents=True, exist_ok=True)

    def add(
        self,
        label: int,
        crop: np.ndarray,
        frame: np.ndarray | None = None,
        predicted: int | None = None,
        confidence: float | None = None,
    ) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        path = self.samples / f"{label:02d}" / f"{stamp}.png"
        imwrite(path, crop)
        if frame is not None:
            imwrite(self.frames / f"{stamp}.jpg", frame, ".jpg", [cv2.IMWRITE_JPEG_QUALITY, 90])
        log_path = self.root / "log.csv"
        new = not log_path.exists()
        with open(log_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["timestamp", "label", "predicted", "confidence"])
            w.writerow([stamp, label, predicted or "", f"{confidence:.3f}" if confidence is not None else ""])
        return path

    def counts(self) -> dict[int, int]:
        return {v: len(list((self.samples / f"{v:02d}").glob("*.png"))) for v in range(1, 21)}

    def items(self) -> list[tuple[Path, int]]:
        out = []
        for v in range(1, 21):
            out += [(p, v) for p in sorted((self.samples / f"{v:02d}").glob("*.png"))]
        return out
