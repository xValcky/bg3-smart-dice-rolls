"""Synthetic check of the throw detector on a generated clip.

Takes a photo with the d20 lying on the table, cuts the die and a piece of
empty table out of it and animates: camera shake, a throw, shake while the die
rests, a table bump, picking the die up, a second throw. Sensor noise and a die
shadow are added. Prints the detector events and checks them.

  python tools/synthetic_motion_test.py PHOTO [--die X Y R] [--table X0 Y0 X1 Y1] [--save clip.mp4]
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from realdice.motion import ThrowDetector  # noqa: E402

W, H, FPS = 640, 360, 30
DIE_R = 38  # die radius in the synthetic frame


def load(path: str) -> np.ndarray:
    img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise SystemExit(f"cannot read {path}")
    return img


def make_sprite(photo, cx, cy, r):
    side = 2 * r
    patch = photo[cy - r : cy + r, cx - r : cx + r].copy()
    mask = np.zeros((side, side), np.float32)
    cv2.circle(mask, (r, r), int(r * 0.97), 1.0, -1, cv2.LINE_AA)
    k = 2 * DIE_R / side
    patch = cv2.resize(patch, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    mask = cv2.resize(mask, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    return patch, mask


def rotate(img, angle):
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    return cv2.warpAffine(img, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)


def compose(bg, sprite, mask, x, y, angle, shadow=True):
    out = bg.astype(np.float32)
    if x is None:
        return out
    sp, mk = rotate(sprite, angle).astype(np.float32), rotate(mask, angle)
    h, w = mk.shape
    x0, y0 = int(round(x - w / 2)), int(round(y - h / 2))
    if shadow:
        sh = np.zeros((H, W), np.float32)
        cv2.circle(sh, (int(x) + 7, int(y) + 7), DIE_R, 0.3, -1, cv2.LINE_AA)
        sh = cv2.GaussianBlur(sh, (0, 0), 6)
        out *= (1 - sh)[..., None]
    xa, ya = max(x0, 0), max(y0, 0)
    xb, yb = min(x0 + w, W), min(y0 + h, H)
    if xb <= xa or yb <= ya:
        return out
    m = mk[ya - y0 : yb - y0, xa - x0 : xb - x0, None]
    out[ya:yb, xa:xb] = out[ya:yb, xa:xb] * (1 - m) + sp[ya - y0 : yb - y0, xa - x0 : xb - x0] * m
    return out


def shift(img, dx, dy):
    m = np.float32([[1, 0, dx], [0, 1, dy]])
    return cv2.warpAffine(img, m, (W, H), borderMode=cv2.BORDER_REFLECT)


def build_clip(photo, die, table):
    rng = np.random.default_rng(7)
    x0, y0, x1, y1 = table
    bg = cv2.resize(photo[y0:y1, x0:x1], (W, H), interpolation=cv2.INTER_AREA)
    sprite, mask = make_sprite(photo, *die)

    frames = []
    expected = []  # (kind, t_min, t_max, pos)

    def add(n, pos_fn, shake=0.0, gain=1.0):
        for i in range(n):
            x, y, a = pos_fn(i, n)
            f = compose(bg, sprite, mask, x, y, a)
            if shake:
                f = shift(f, rng.uniform(-shake, shake), rng.uniform(-shake, shake))
            f = f * gain + rng.normal(0, 2.0, f.shape)
            frames.append(np.clip(f, 0, 255).astype(np.uint8))

    rest1 = (420.0, 200.0, 25.0)
    rest2 = (190.0, 250.0, 140.0)
    t = lambda: len(frames) / FPS  # noqa: E731

    add(30, lambda i, n: (None, None, 0))                         # empty table (background)
    add(12, lambda i, n: (None, None, 0), shake=4.0)              # camera shake, empty
    add(20, lambda i, n: (None, None, 0))
    # throw 1: from the left edge, bouncing and spinning, then rest
    add(24, lambda i, n: (-40 + (rest1[0] + 40) * (1 - (1 - i / n) ** 2),
                           rest1[1] + 60 * abs(math.sin(i / n * 3 * math.pi)) * (1 - i / n),
                           rest1[2] + 720 * (1 - i / n)))
    expected.append(("settled", t(), t() + 1.5, rest1[:2]))
    add(50, lambda i, n: rest1)
    add(12, lambda i, n: rest1, shake=4.0)                         # shake with the die resting
    add(30, lambda i, n: rest1)
    add(3, lambda i, n: (rest1[0] + 1, rest1[1], rest1[2]), gain=1.05)  # table bump + light flicker
    add(30, lambda i, n: (rest1[0] + 1, rest1[1], rest1[2]))
    # die picked up: leaves at the top
    add(15, lambda i, n: (rest1[0], rest1[1] - (rest1[1] + 60) * i / n, rest1[2]))
    expected.append(("cleared", t(), t() + 1.5, None))
    add(45, lambda i, n: (None, None, 0))
    # throw 2
    add(26, lambda i, n: (W + 40 - (W + 40 - rest2[0]) * (1 - (1 - i / n) ** 2),
                           rest2[1] - 50 * abs(math.sin(i / n * 2 * math.pi)) * (1 - i / n),
                           rest2[2] - 900 * (1 - i / n)))
    expected.append(("settled", t(), t() + 1.5, rest2[:2]))
    add(50, lambda i, n: rest2)
    return frames, expected


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("photo")
    ap.add_argument("--die", type=int, nargs=3, default=[968, 708, 100], metavar=("X", "Y", "R"))
    ap.add_argument("--table", type=int, nargs=4, default=[1240, 300, 2000, 728], metavar=("X0", "Y0", "X1", "Y1"))
    ap.add_argument("--save")
    args = ap.parse_args()

    photo = load(args.photo)
    frames, expected = build_clip(photo, args.die, args.table)
    if args.save:
        wr = cv2.VideoWriter(args.save, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (W, H))
        for f in frames:
            wr.write(f)
        wr.release()

    det = ThrowDetector()
    det.set_background(frames[10])
    got = []
    for i, f in enumerate(frames):
        for ev in det.update(f, i / FPS):
            pos = (ev.die.cx, ev.die.cy) if ev.die else None
            got.append((ev.kind, i / FPS, pos))
            where = f" at ({pos[0]:.0f},{pos[1]:.0f}) r={ev.die.r:.0f}" if pos else ""
            print(f"{i / FPS:6.2f}s  {ev.kind:8s}{where}  {ev.note}")

    final = [g for g in got if g[0] in ("settled", "cleared", "ignored")]
    ok = len(final) == len(expected)
    for (kind, t0, t1, pos), (gk, gt, gpos) in zip(expected, final):
        good = gk == kind and t0 <= gt <= t1
        if good and pos is not None:
            good = gpos is not None and math.hypot(gpos[0] - pos[0], gpos[1] - pos[1]) < 0.3 * DIE_R
        print(f"[{'OK' if good else 'FAIL'}] expected {kind} in {t0:.2f}-{t1:.2f}s, got {gk} at {gt:.2f}s {gpos}")
        ok &= good
    throws = sum(1 for g in got if g[0] == "throw")
    print(f"throw events: {throws} (expected 3: two throws + pick-up)")
    ok &= throws == 3
    print("ALL OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
