"""Throw detector: tells a real throw from camera shake or a bumped table,
waits for the die to stop, then finds where it lies.

Pipeline per frame (on the tray ROI, downscaled to PROC_WIDTH):
  1. global shift between consecutive frames (phase correlation) is undone,
     so a shaking phone does not look like motion; brightness is normalized;
  2. WAITING -> ROLLING when enough pixels change for `throw_frames` frames;
  3. ROLLING -> settled when almost nothing changes for `settle_seconds`;
  4. the die is the largest blob that differs from the empty-table background
     in colour (Lab a/b) or by being brighter; shadows only get darker, so they
     are ignored. No die -> "cleared"; same die in the same place as before the
     motion -> "ignored" (table bumped).

CLI for tuning on recorded clips:
  python -m realdice.motion --record clip.mp4 --source 0
  python -m realdice.motion --replay clip.mp4 --background bg.png --show --crops out/
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, fields
from pathlib import Path

import cv2
import numpy as np

PROC_WIDTH = 320
MAX_SHIFT = 20.0  # px at processing scale
CROP_SCALE = 1.3  # crop side = 2 * CROP_SCALE * die radius
CROP_SIZE = 128

_K3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
_K7 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))


@dataclass
class MotionParams:
    diff_threshold: float = 18.0
    throw_fraction: float = 0.004
    throw_frames: int = 3
    still_fraction: float = 0.0015
    settle_seconds: float = 0.6
    chroma_threshold: float = 22.0
    bright_threshold: float = 30.0
    dark_ratio: float = 0.6
    min_die_fraction: float = 0.002
    max_die_fraction: float = 0.25

    @classmethod
    def from_dict(cls, d: dict[str, str]) -> "MotionParams":
        kwargs = {}
        for f in fields(cls):
            if f.name in d:
                kwargs[f.name] = int(float(d[f.name])) if f.type in (int, "int") else float(d[f.name])
        return cls(**kwargs)


@dataclass
class DieBlob:
    cx: float  # full-frame pixels
    cy: float
    r: float
    area_fraction: float


@dataclass
class Event:
    kind: str  # "throw" | "settled" | "cleared" | "ignored"
    t: float
    frame: np.ndarray | None = None
    die: DieBlob | None = None
    crop: np.ndarray | None = None
    note: str = ""


@dataclass
class _Prep:
    gray: np.ndarray  # float32, blurred
    lab: np.ndarray  # int16
    scale: float  # processing px per frame px
    offset: tuple[int, int]  # ROI origin in frame px


def extract_crop(frame: np.ndarray, die: DieBlob, scale: float = CROP_SCALE, size: int = CROP_SIZE) -> np.ndarray:
    half = max(4, int(round(die.r * scale)))
    cx, cy = int(round(die.cx)), int(round(die.cy))
    x0, y0, x1, y1 = cx - half, cy - half, cx + half, cy + half
    h, w = frame.shape[:2]
    pad = max(0, -x0, -y0, x1 - w, y1 - h)
    src = cv2.copyMakeBorder(frame, pad, pad, pad, pad, cv2.BORDER_REPLICATE) if pad else frame
    patch = src[y0 + pad : y1 + pad, x0 + pad : x1 + pad]
    return cv2.resize(patch, (size, size), interpolation=cv2.INTER_AREA)


def _sharpness(gray: np.ndarray) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


class ThrowDetector:
    WAITING = "waiting"
    ROLLING = "rolling"

    def __init__(self, params: MotionParams | None = None, roi: tuple[float, float, float, float] = (0, 0, 1, 1)):
        self.p = params or MotionParams()
        self.roi = roi
        self.background: np.ndarray | None = None
        self._bg_prep: _Prep | None = None
        self._window: np.ndarray | None = None
        self._prev: _Prep | None = None
        self._pre: tuple[np.ndarray, _Prep] | None = None
        self.state = self.WAITING
        self._move_count = 0
        self._still_since: float | None = None
        self._settle: list[tuple[np.ndarray, _Prep]] = []
        # debug / UI
        self.motion_fraction = 0.0
        self.shift = (0.0, 0.0)
        self.last_die: DieBlob | None = None

    # configuration -----------------------------------------------------
    def set_params(self, params: MotionParams) -> None:
        self.p = params

    def set_roi(self, roi: tuple[float, float, float, float]) -> None:
        self.roi = roi
        self._prev = None
        self._pre = None
        self._bg_prep = None
        self.reset()

    def set_background(self, frame: np.ndarray | None) -> None:
        self.background = None if frame is None else frame.copy()
        self._bg_prep = None
        self.last_die = None

    def reset(self) -> None:
        """Forget the current throw (keeps background and the pre-throw frame)."""
        self.state = self.WAITING
        self._move_count = 0
        self._still_since = None
        self._settle = []

    # processing ----------------------------------------------------------
    def roi_rect(self, frame_shape) -> tuple[int, int, int, int]:
        h, w = frame_shape[:2]
        x, y, rw, rh = self.roi
        x0 = int(round(min(max(x, 0.0), 1.0) * w))
        y0 = int(round(min(max(y, 0.0), 1.0) * h))
        x1 = int(round(min(max(x + rw, 0.0), 1.0) * w))
        y1 = int(round(min(max(y + rh, 0.0), 1.0) * h))
        if x1 - x0 < 16 or y1 - y0 < 16:
            return 0, 0, w, h
        return x0, y0, x1, y1

    def _prep(self, frame: np.ndarray) -> _Prep:
        x0, y0, x1, y1 = self.roi_rect(frame.shape)
        roi = frame[y0:y1, x0:x1]
        scale = PROC_WIDTH / roi.shape[1]
        small = cv2.resize(roi, (PROC_WIDTH, max(1, int(round(roi.shape[0] * scale)))), interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (5, 5), 0)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
        lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.int16)
        return _Prep(gray, lab, scale, (x0, y0))

    def _background(self, like: _Prep) -> _Prep | None:
        if self.background is None:
            return None
        if self._bg_prep is None or self._bg_prep.gray.shape != like.gray.shape:
            if self.background.shape[:2] != self._frame_shape:
                return None  # camera resolution changed: background is stale
            self._bg_prep = self._prep(self.background)
        return self._bg_prep

    def _motion(self, prev: np.ndarray, cur: np.ndarray) -> tuple[float, float, tuple[float, float]]:
        h, w = cur.shape
        if self._window is None or self._window.shape != cur.shape:
            self._window = cv2.createHanningWindow((w, h), cv2.CV_32F)
        (dx, dy), response = cv2.phaseCorrelate(prev, cur, self._window)
        if abs(dx) > MAX_SHIFT or abs(dy) > MAX_SHIFT or response < 0.1:
            dx = dy = 0.0
        if abs(dx) > 0.3 or abs(dy) > 0.3:
            m = np.float32([[1, 0, -dx], [0, 1, -dy]])
            cur = cv2.warpAffine(cur, m, (w, h), borderMode=cv2.BORDER_REPLICATE)
        mean_prev, mean_cur = float(prev.mean()), float(cur.mean())
        if mean_cur > 1.0:
            cur = cur * (mean_prev / mean_cur)
        mask = (cv2.absdiff(prev, cur) > self.p.diff_threshold).astype(np.uint8)
        b = int(math.ceil(max(abs(dx), abs(dy)))) + 2
        mask[:b, :] = 0
        mask[-b:, :] = 0
        mask[:, :b] = 0
        mask[:, -b:] = 0
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _K3)
        fraction = float(mask.mean())
        n, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        largest = float(stats[1:, cv2.CC_STAT_AREA].max()) / mask.size if n > 1 else 0.0
        return fraction, largest, (dx, dy)

    def _find_die(self, cur: _Prep, ref: _Prep) -> tuple[DieBlob | None, float]:
        d = cur.lab - ref.lab
        chroma = np.abs(d[..., 1]) + np.abs(d[..., 2])
        # a shadow darkens the table moderately and keeps its colour; the die is
        # either differently coloured, brighter, or much darker than any shadow
        ratio = (cur.lab[..., 0].astype(np.float32) + 1.0) / (ref.lab[..., 0].astype(np.float32) + 1.0)
        mask = (
            (chroma > self.p.chroma_threshold)
            | (d[..., 0] > self.p.bright_threshold)
            | (ratio < self.p.dark_ratio)
        ).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, _K3)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _K7)
        changed = float(mask.mean())
        n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        best, best_area = 0, 0
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            frac = area / mask.size
            if self.p.min_die_fraction <= frac <= self.p.max_die_fraction and area > best_area:
                best, best_area = i, area
        if not best:
            return None, changed
        comp = (labels == best).astype(np.uint8)
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        (cx, cy), r = cv2.minEnclosingCircle(max(contours, key=cv2.contourArea))
        x0, y0 = cur.offset
        s = cur.scale
        return DieBlob(x0 + cx / s, y0 + cy / s, r / s, best_area / mask.size), changed

    @staticmethod
    def _same_die(a: DieBlob, fa: np.ndarray, b: DieBlob, fb: np.ndarray) -> bool:
        if math.hypot(a.cx - b.cx, a.cy - b.cy) > 0.35 * max(a.r, b.r):
            return False
        ga = cv2.cvtColor(extract_crop(fa, a, 1.0, 48), cv2.COLOR_BGR2GRAY)
        gb = cv2.cvtColor(extract_crop(fb, a, 1.0, 48), cv2.COLOR_BGR2GRAY)
        score = float(cv2.matchTemplate(ga, gb, cv2.TM_CCOEFF_NORMED)[0, 0])
        return score > 0.85

    def _evaluate(self, t: float) -> Event:
        frame, pr = max(self._settle, key=lambda fp: _sharpness(fp[1].gray))
        pre_frame, pre_pr = self._pre if self._pre else (frame, pr)
        bg = self._background(pr)

        if bg is not None:
            die, changed = self._find_die(pr, bg)
            if die is None:
                gray_changed = float((cv2.absdiff(pr.gray, bg.gray) > self.p.diff_threshold).mean())
                if changed < 0.002 and gray_changed < 0.002:
                    # table is empty again: refresh the background (lighting drifts)
                    self.background = frame.copy()
                    self._bg_prep = pr
                self.last_die = None
                return Event("cleared", t, frame=frame, note="на столе нет кубика")
            pre_die, _ = self._find_die(pre_pr, bg)
            if pre_die is not None and self._same_die(die, frame, pre_die, pre_frame):
                self.last_die = die
                return Event("ignored", t, frame=frame, die=die, note="кубик остался как был")
        else:
            die, _ = self._find_die(pr, pre_pr)
            if die is None:
                return Event("ignored", t, frame=frame, note="изменений нет (запомни пустой стол)")

        self.last_die = die
        return Event("settled", t, frame=frame, die=die, crop=extract_crop(frame, die))

    def update(self, frame: np.ndarray, t: float) -> list[Event]:
        self._frame_shape = frame.shape[:2]
        pr = self._prep(frame)
        events: list[Event] = []
        if self._prev is None or self._prev.gray.shape != pr.gray.shape:
            self._prev = pr
            self._pre = (frame, pr)
            return events

        fraction, largest, shift = self._motion(self._prev.gray, pr.gray)
        self.motion_fraction, self.shift = fraction, shift
        moving = fraction > self.p.throw_fraction and largest > 0.3 * self.p.min_die_fraction
        still = fraction < self.p.still_fraction

        if self.state == self.WAITING:
            if moving:
                self._move_count += 1
                if self._move_count >= self.p.throw_frames:
                    self.state = self.ROLLING
                    self._still_since = None
                    self._settle = []
                    events.append(Event("throw", t))
            else:
                self._move_count = 0
                if still:
                    self._pre = (frame, pr)
        else:  # ROLLING
            if still:
                if self._still_since is None:
                    self._still_since = t
                    self._settle = []
                self._settle.append((frame, pr))
                del self._settle[:-6]
                if t - self._still_since >= self.p.settle_seconds:
                    events.append(self._evaluate(t))
                    self.reset()
                    self._pre = (frame, pr)
            else:
                self._still_since = None
                self._settle = []

        self._prev = pr
        return events

    _frame_shape: tuple[int, int] = (0, 0)


# --------------------------------------------------------------------------- CLI
def _draw(frame: np.ndarray, det: ThrowDetector, label: str) -> np.ndarray:
    out = frame.copy()
    x0, y0, x1, y1 = det.roi_rect(frame.shape)
    cv2.rectangle(out, (x0, y0), (x1 - 1, y1 - 1), (255, 200, 0), 2)
    if det.last_die:
        d = det.last_die
        cv2.circle(out, (int(d.cx), int(d.cy)), int(d.r), (0, 255, 0), 2)
    txt = f"{det.state} motion={det.motion_fraction * 100:.2f}% shift={det.shift[0]:+.1f},{det.shift[1]:+.1f} {label}"
    cv2.putText(out, txt, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3)
    cv2.putText(out, txt, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 255, 255), 1)
    return out


def _replay(args) -> None:
    cap = cv2.VideoCapture(args.replay)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    det = ThrowDetector(roi=tuple(args.roi))
    if args.background:
        det.set_background(cv2.imdecode(np.fromfile(args.background, np.uint8), cv2.IMREAD_COLOR))
    crops = Path(args.crops) if args.crops else None
    if crops:
        crops.mkdir(parents=True, exist_ok=True)
    idx, last = 0, ""
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        t = idx / fps
        for ev in det.update(frame, t):
            last = ev.kind
            where = f" at ({ev.die.cx:.0f},{ev.die.cy:.0f}) r={ev.die.r:.0f}" if ev.die else ""
            print(f"{t:7.2f}s  {ev.kind:8s}{where}  {ev.note}")
            if crops and ev.crop is not None:
                ok_enc, buf = cv2.imencode(".png", ev.crop)
                if ok_enc:
                    buf.tofile(str(crops / f"{idx:06d}.png"))
        if args.show:
            cv2.imshow("replay", _draw(frame, det, last))
            if cv2.waitKey(max(1, int(1000 / fps))) & 0xFF == ord("q"):
                break
        idx += 1
    cv2.destroyAllWindows()


def _record(args) -> None:
    src = int(args.source) if args.source.isdigit() else args.source
    cap = cv2.VideoCapture(src, cv2.CAP_DSHOW) if isinstance(src, int) else cv2.VideoCapture(src)
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    writer = None
    print("q = stop, b = save empty-table background next to the clip")
    while True:
        ok, frame = cap.read()
        if not ok:
            continue
        if writer is None:
            h, w = frame.shape[:2]
            writer = cv2.VideoWriter(args.record, cv2.VideoWriter_fourcc(*"mp4v"), 30.0, (w, h))
        writer.write(frame)
        cv2.imshow("record", frame)
        key = cv2.waitKey(1) & 0xFF
        if key == ord("q"):
            break
        if key == ord("b"):
            bg_path = Path(args.record).with_suffix(".background.png")
            ok_enc, buf = cv2.imencode(".png", frame)
            if ok_enc:
                buf.tofile(str(bg_path))
                print("background saved:", bg_path)
    if writer:
        writer.release()
    cap.release()
    cv2.destroyAllWindows()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--replay")
    ap.add_argument("--record")
    ap.add_argument("--source", default="0")
    ap.add_argument("--background")
    ap.add_argument("--roi", type=float, nargs=4, default=[0, 0, 1, 1], metavar=("X", "Y", "W", "H"))
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--crops")
    args = ap.parse_args()
    if args.record:
        _record(args)
    elif args.replay:
        _replay(args)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
