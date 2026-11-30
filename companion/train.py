"""Train the d20 classifier on data/samples and export model/d20.onnx.

  python train.py                 # default: hold out 20% to report accuracy, then fit on everything
  python train.py --epochs 60
  python train.py --data other/data --out other/model

Needs torch (CPU is fine): a few hundred crops train in a couple of minutes.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn

from realdice.config import app_dir
from realdice.dataset import Dataset, imread
from realdice.recognizer import CROP_SIZE, FACE_FRACTION, LABELS, MODEL_INPUT, TTA_ANGLES, model_view, to_input


def augment(crop: np.ndarray, rng: random.Random) -> np.ndarray:
    c = CROP_SIZE / 2
    m = cv2.getRotationMatrix2D((c, c), rng.uniform(0, 360), rng.uniform(0.88, 1.12))
    m[:, 2] += (rng.uniform(-7, 7), rng.uniform(-7, 7))
    img = cv2.warpAffine(crop, m, (CROP_SIZE, CROP_SIZE), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)

    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV).astype(np.float32)
    hsv[..., 0] = (hsv[..., 0] + rng.uniform(-4, 4)) % 180
    hsv[..., 1] *= rng.uniform(0.75, 1.25)
    hsv[..., 2] = hsv[..., 2] * rng.uniform(0.7, 1.3) + rng.uniform(-15, 15)
    img = cv2.cvtColor(np.clip(hsv, 0, 255).astype(np.uint8), cv2.COLOR_HSV2BGR)

    if rng.random() < 0.3:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.6, 1.6))
    if rng.random() < 0.3:
        img = np.clip(img + np.random.normal(0, rng.uniform(2, 7), img.shape), 0, 255).astype(np.uint8)
    return model_view(img)


class Net(nn.Module):
    def __init__(self, n_classes: int = len(LABELS)):
        super().__init__()

        def block(i: int, o: int) -> nn.Sequential:
            return nn.Sequential(
                nn.Conv2d(i, o, 3, padding=1, bias=False), nn.BatchNorm2d(o), nn.ReLU(inplace=True),
                nn.Conv2d(o, o, 3, padding=1, bias=False), nn.BatchNorm2d(o), nn.ReLU(inplace=True),
                nn.MaxPool2d(2),
            )

        self.features = nn.Sequential(block(3, 32), block(32, 64), block(64, 96), block(96, 128))
        self.head = nn.Sequential(nn.AdaptiveAvgPool2d(1), nn.Flatten(), nn.Dropout(0.3), nn.Linear(128, n_classes))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.head(self.features(x))


def split(items: list[tuple[np.ndarray, int]], holdout: float, rng: random.Random):
    by_label = defaultdict(list)
    for it in items:
        by_label[it[1]].append(it)
    train, val = [], []
    for label_items in by_label.values():
        rng.shuffle(label_items)
        k = int(len(label_items) * holdout) if len(label_items) >= 3 else 0
        val += label_items[:k]
        train += label_items[k:]
    return train, val


def fit(train: list[tuple[np.ndarray, int]], epochs: int, views_per_sample: int, seed: int) -> Net:
    rng = random.Random(seed)
    torch.manual_seed(seed)
    net = Net()
    opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=3e-3, total_steps=epochs * ((len(train) * views_per_sample + 63) // 64)
    )
    loss_fn = nn.CrossEntropyLoss(label_smoothing=0.05)
    for epoch in range(epochs):
        net.train()
        batch = [(augment(crop, rng), LABELS.index(label)) for crop, label in train for _ in range(views_per_sample)]
        rng.shuffle(batch)
        total, correct, loss_sum = 0, 0, 0.0
        for i in range(0, len(batch), 64):
            chunk = batch[i : i + 64]
            x = torch.from_numpy(to_input([v for v, _ in chunk]))
            y = torch.tensor([lbl for _, lbl in chunk])
            opt.zero_grad()
            out = net(x)
            loss = loss_fn(out, y)
            loss.backward()
            opt.step()
            sched.step()
            loss_sum += loss.item() * len(chunk)
            correct += int((out.argmax(1) == y).sum())
            total += len(chunk)
        if epoch % 5 == 4 or epoch == epochs - 1:
            print(f"  epoch {epoch + 1:3d}/{epochs}  loss {loss_sum / total:.3f}  train acc {correct / total:.3f}", flush=True)
    return net


@torch.no_grad()
def predict(net: Net, crop: np.ndarray) -> np.ndarray:
    net.eval()
    x = torch.from_numpy(to_input([model_view(crop, a) for a in TTA_ANGLES]))
    return torch.softmax(net(x), dim=1).mean(0).numpy()


def evaluate(net: Net, val: list[tuple[np.ndarray, int]]) -> dict:
    confusions = Counter()
    correct = 0
    for crop, label in val:
        guess = LABELS[int(np.argmax(predict(net, crop)))]
        correct += guess == label
        if guess != label:
            confusions[(label, guess)] += 1
    return {"accuracy": correct / max(1, len(val)), "n": len(val), "confusions": confusions.most_common(10)}


def export(net: Net, out_dir: Path, meta: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    net.eval()
    dummy = torch.zeros(1, 3, MODEL_INPUT, MODEL_INPUT)
    tmp = out_dir / "d20.onnx.tmp"
    try:
        torch.onnx.export(
            net, (dummy,), str(tmp), input_names=["input"], output_names=["logits"],
            dynamic_axes={"input": {0: "n"}, "logits": {0: "n"}}, opset_version=17, dynamo=False,
        )
    except TypeError:  # older torch without the dynamo argument
        torch.onnx.export(
            net, (dummy,), str(tmp), input_names=["input"], output_names=["logits"],
            dynamic_axes={"input": {0: "n"}, "logits": {0: "n"}}, opset_version=17,
        )
    tmp.replace(out_dir / "d20.onnx")
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=app_dir() / "data")
    ap.add_argument("--out", type=Path, default=app_dir() / "model")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--views", type=int, default=12, help="augmented views per sample per epoch")
    ap.add_argument("--holdout", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    ds = Dataset(args.data)
    items = [(img, label) for path, label in ds.items() if (img := imread(path)) is not None]
    counts = Counter(label for _, label in items)
    print(f"Samples: {len(items)}  per face: " + " ".join(f"{v}:{counts.get(v, 0)}" for v in LABELS), flush=True)
    missing = [v for v in LABELS if counts.get(v, 0) == 0]
    if len(items) < 20 or missing:
        print(f"Not enough data: every face needs at least one sample (missing: {missing}).")
        return 2

    t0 = time.time()
    rng = random.Random(args.seed)
    report = {}
    if args.holdout > 0:
        train, val = split(items, args.holdout, rng)
        if val:
            print(f"Validation run: train {len(train)}, holdout {len(val)}", flush=True)
            net = fit(train, args.epochs, args.views, args.seed)
            report = evaluate(net, val)
            print(f"Holdout accuracy: {report['accuracy']:.3f} on {report['n']} samples", flush=True)
            for (truth, guess), n in report["confusions"]:
                print(f"  {truth} -> {guess}: {n}")

    print(f"Final fit on all {len(items)} samples", flush=True)
    net = fit(items, args.epochs, args.views, args.seed)
    meta = {
        "trained_at": time.strftime("%Y-%m-%d %H:%M"),
        "samples": len(items),
        "holdout_accuracy": round(report.get("accuracy", 0.0), 4) if report else None,
        "holdout_n": report.get("n", 0) if report else 0,
        "face_fraction": FACE_FRACTION,
        "model_input": MODEL_INPUT,
    }
    export(net, args.out, meta)
    print(f"Saved {args.out / 'd20.onnx'} in {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
