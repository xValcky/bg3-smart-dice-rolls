"""d20 top-face classifier (ONNX) trained on the player's own dice.

Input: the 128x128 die crop from motion.extract_crop (die centred, some table
around). The model sees the central FACE_FRACTION of it - the top face with its
number - at MODEL_INPUT px. The number can be rotated any way, so prediction
averages the model over TTA_ANGLES rotations.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import cv2
import numpy as np

log = logging.getLogger(__name__)

CROP_SIZE = 128
MODEL_INPUT = 64
FACE_FRACTION = 0.55
TTA_ANGLES = tuple(range(0, 360, 30))
LABELS = tuple(range(1, 21))
MEAN, STD = 0.5, 0.25


def model_view(crop: np.ndarray, angle: float = 0.0) -> np.ndarray:
    """Rotate the die crop around its centre and cut the top-face window."""
    if crop.shape[:2] != (CROP_SIZE, CROP_SIZE):
        crop = cv2.resize(crop, (CROP_SIZE, CROP_SIZE), interpolation=cv2.INTER_AREA)
    if angle:
        c = CROP_SIZE / 2
        m = cv2.getRotationMatrix2D((c, c), angle, 1.0)
        crop = cv2.warpAffine(crop, m, (CROP_SIZE, CROP_SIZE), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    side = int(round(CROP_SIZE * FACE_FRACTION))
    o = (CROP_SIZE - side) // 2
    return cv2.resize(crop[o : o + side, o : o + side], (MODEL_INPUT, MODEL_INPUT), interpolation=cv2.INTER_AREA)


def to_input(views: list[np.ndarray]) -> np.ndarray:
    """BGR uint8 views -> float32 NCHW RGB, normalized."""
    x = np.stack([cv2.cvtColor(v, cv2.COLOR_BGR2RGB) for v in views]).astype(np.float32) / 255.0
    x = (x - MEAN) / STD
    return np.ascontiguousarray(x.transpose(0, 3, 1, 2))


def _softmax(z: np.ndarray) -> np.ndarray:
    z = z - z.max(axis=1, keepdims=True)
    e = np.exp(z)
    return e / e.sum(axis=1, keepdims=True)


class Recognizer:
    def __init__(self, model_dir: Path):
        self.model_path = model_dir / "d20.onnx"
        self.meta_path = model_dir / "meta.json"
        self.session = None
        self.meta: dict = {}
        self.reload()

    @property
    def available(self) -> bool:
        return self.session is not None

    def reload(self) -> None:
        self.session = None
        self.meta = {}
        if not self.model_path.is_file():
            return
        try:
            import onnxruntime as ort

            self.session = ort.InferenceSession(str(self.model_path), providers=["CPUExecutionProvider"])
            if self.meta_path.is_file():
                self.meta = json.loads(self.meta_path.read_text(encoding="utf-8"))
            log.info("Model loaded: %s %s", self.model_path, self.meta)
        except Exception:
            log.exception("Cannot load model %s", self.model_path)
            self.session = None

    def predict(self, crop: np.ndarray, top: int = 3) -> list[tuple[int, float]]:
        if self.session is None:
            return []
        x = to_input([model_view(crop, a) for a in TTA_ANGLES])
        name = self.session.get_inputs()[0].name
        logits = self.session.run(None, {name: x})[0]
        probs = _softmax(logits).mean(axis=0)
        order = np.argsort(probs)[::-1][:top]
        return [(LABELS[i], float(probs[i])) for i in order]
