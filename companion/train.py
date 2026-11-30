"""Train the d20 classifier on data/samples and export model/d20.onnx.

  python train.py                 # default: hold out 20% to report accuracy, then fit on everything
  python train.py --epochs 60
  python train.py --device cpu    # force CPU (default: the NVIDIA GPU when torch sees one)
  python train.py --data other/data --out other/model

Augmentation runs on the same device as the network, a whole batch at once:
one grid_sample does the random rotation / scale / shift *and* cuts the top-face
window exactly like recognizer.model_view, then colour, blur and noise jitter.
Accuracy is measured with the app's own preprocessing (model_view + TTA).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from realdice.config import app_dir
from realdice.dataset import Dataset, imread
from realdice.recognizer import (
    CROP_SIZE, FACE_FRACTION, LABELS, MEAN, MODEL_INPUT, STD, TTA_ANGLES, model_view, to_input,
)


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


# ----------------------------------------------------------------------------- augmentation
def to_tensor(items: list[tuple[np.ndarray, int]], device: torch.device) -> tuple[torch.Tensor, torch.Tensor]:
    """Die crops (BGR uint8, CROP_SIZE^2) -> float RGB [0,1] NCHW on device, + class indices."""
    crops = [c if c.shape[:2] == (CROP_SIZE, CROP_SIZE) else cv2.resize(c, (CROP_SIZE, CROP_SIZE)) for c, _ in items]
    x = np.stack([cv2.cvtColor(c, cv2.COLOR_BGR2RGB) for c in crops]).astype(np.float32) / 255.0
    y = [LABELS.index(label) for _, label in items]
    return (torch.from_numpy(x).permute(0, 3, 1, 2).contiguous().to(device),
            torch.tensor(y, dtype=torch.long, device=device))


_GRAY = torch.tensor([0.299, 0.587, 0.114]).view(1, 3, 1, 1)
_BLUR = torch.tensor([[1.0, 2.0, 1.0], [2.0, 4.0, 2.0], [1.0, 2.0, 1.0]]) / 16.0


def augment_batch(x: torch.Tensor) -> torch.Tensor:
    """x: B,3,CROP,CROP in [0,1] -> normalized B,3,MODEL_INPUT,MODEL_INPUT."""
    b, dev = x.shape[0], x.device
    angle = torch.rand(b, device=dev) * 2 * math.pi
    scale = torch.empty(b, device=dev).uniform_(0.88, 1.12)
    shift = torch.empty(b, 2, device=dev).uniform_(-7, 7) * (2.0 / CROP_SIZE)  # px -> normalized

    # output pixel u in [-1,1] looks at u*FACE_FRACTION of the augmented crop,
    # which comes from R(-angle)/scale * (p - shift) of the original crop
    cos, sin = torch.cos(angle) / scale, torch.sin(angle) / scale
    rot = torch.stack([torch.stack([cos, sin], 1), torch.stack([-sin, cos], 1)], 1)  # B,2,2
    theta = torch.cat([rot * FACE_FRACTION, -(rot @ shift.unsqueeze(2))], 2)  # B,2,3
    grid = F.affine_grid(theta, (b, 3, MODEL_INPUT, MODEL_INPUT), align_corners=False)
    out = F.grid_sample(x, grid, mode="bilinear", padding_mode="reflection", align_corners=False)

    # colour: brightness, offset, saturation
    gray = (out * _GRAY.to(dev)).sum(1, keepdim=True)
    sat = torch.empty(b, 1, 1, 1, device=dev).uniform_(0.75, 1.25)
    out = gray + (out - gray) * sat
    out = out * torch.empty(b, 1, 1, 1, device=dev).uniform_(0.7, 1.3)
    out = out + torch.empty(b, 1, 1, 1, device=dev).uniform_(-15 / 255, 15 / 255)

    # blur for ~30%, noise for ~30%
    blurred = F.conv2d(F.pad(out, (1, 1, 1, 1), mode="reflect"), _BLUR.to(dev).expand(3, 1, 3, 3), groups=3)
    out = torch.where(torch.rand(b, 1, 1, 1, device=dev) < 0.3, blurred, out)
    noisy = out + torch.randn_like(out) * torch.empty(b, 1, 1, 1, device=dev).uniform_(2 / 255, 7 / 255)
    out = torch.where(torch.rand(b, 1, 1, 1, device=dev) < 0.3, noisy, out)

    return (out.clamp(0, 1) - MEAN) / STD


# ----------------------------------------------------------------------------- training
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


def fit(
    train: list[tuple[np.ndarray, int]], epochs: int, views_per_sample: int, batch: int,
    seed: int, device: torch.device,
) -> Net:
    torch.manual_seed(seed)
    x_all, y_all = to_tensor(train, device)
    n = len(train)
    steps_per_epoch = max(1, (n * views_per_sample + batch - 1) // batch)

    net = Net().to(device)
    opt = torch.optim.AdamW(net.parameters(), lr=2e-3, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=3e-3, total_steps=epochs * steps_per_epoch)
    loss_fn = nn.CrossEntropyLoss(label_smoothing=0.05)

    for epoch in range(epochs):
        net.train()
        order = torch.randperm(n * views_per_sample, device=device) % n
        loss_sum = torch.zeros((), device=device)
        correct = torch.zeros((), device=device, dtype=torch.long)
        for i in range(steps_per_epoch):
            idx = order[i * batch : (i + 1) * batch]
            with torch.no_grad():
                xb = augment_batch(x_all[idx])
            yb = y_all[idx]
            opt.zero_grad(set_to_none=True)
            out = net(xb)
            loss = loss_fn(out, yb)
            loss.backward()
            opt.step()
            sched.step()
            loss_sum += loss.detach() * len(idx)
            correct += (out.argmax(1) == yb).sum()
        if epoch % 5 == 4 or epoch == epochs - 1:
            total = n * views_per_sample
            print(f"  epoch {epoch + 1:3d}/{epochs}  loss {loss_sum.item() / total:.3f}  "
                  f"train acc {correct.item() / total:.3f}", flush=True)
    return net


@torch.no_grad()
def predict_many(net: Net, crops: list[np.ndarray], device: torch.device) -> np.ndarray:
    """Exactly the app's preprocessing: model_view at every TTA angle, softmax averaged."""
    net.eval()
    views = [model_view(c, a) for c in crops for a in TTA_ANGLES]
    probs = torch.softmax(net(torch.from_numpy(to_input(views)).to(device)), dim=1)
    return probs.view(len(crops), len(TTA_ANGLES), -1).mean(1).cpu().numpy()


def evaluate(net: Net, val: list[tuple[np.ndarray, int]], device: torch.device) -> dict:
    confusions = Counter()
    correct = 0
    for start in range(0, len(val), 64):
        chunk = val[start : start + 64]
        probs = predict_many(net, [c for c, _ in chunk], device)
        for (_, label), p in zip(chunk, probs):
            guess = LABELS[int(np.argmax(p))]
            correct += guess == label
            if guess != label:
                confusions[(label, guess)] += 1
    return {"accuracy": correct / max(1, len(val)), "n": len(val), "confusions": confusions.most_common(10)}


def export(net: Net, out_dir: Path, meta: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    net = net.to("cpu").eval()
    dummy = torch.zeros(1, 3, MODEL_INPUT, MODEL_INPUT)
    tmp = out_dir / "d20.onnx.tmp"
    kwargs = dict(input_names=["input"], output_names=["logits"],
                  dynamic_axes={"input": {0: "n"}, "logits": {0: "n"}}, opset_version=17)
    try:
        torch.onnx.export(net, (dummy,), str(tmp), dynamo=False, **kwargs)
    except TypeError:  # older torch without the dynamo argument
        torch.onnx.export(net, (dummy,), str(tmp), **kwargs)
    tmp.replace(out_dir / "d20.onnx")
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def pick_device(name: str) -> torch.device:
    if name == "cuda" or (name == "auto" and torch.cuda.is_available()):
        if not torch.cuda.is_available():
            raise SystemExit("CUDA requested but this torch build does not see a GPU")
        torch.backends.cudnn.benchmark = True
        return torch.device("cuda")
    return torch.device("cpu")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=app_dir() / "data")
    ap.add_argument("--out", type=Path, default=app_dir() / "model")
    ap.add_argument("--epochs", type=int, default=40)
    ap.add_argument("--views", type=int, default=12, help="augmented views per sample per epoch")
    ap.add_argument("--batch", type=int, default=128)
    ap.add_argument("--holdout", type=float, default=0.2)
    ap.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    device = pick_device(args.device)
    name = torch.cuda.get_device_name(0) if device.type == "cuda" else "CPU"
    print(f"Device: {name} (torch {torch.__version__})", flush=True)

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
            net = fit(train, args.epochs, args.views, args.batch, args.seed, device)
            report = evaluate(net, val, device)
            print(f"Holdout accuracy: {report['accuracy']:.3f} on {report['n']} samples", flush=True)
            for (truth, guess), n in report["confusions"]:
                print(f"  {truth} -> {guess}: {n}")

    print(f"Final fit on all {len(items)} samples", flush=True)
    net = fit(items, args.epochs, args.views, args.batch, args.seed, device)
    meta = {
        "trained_at": time.strftime("%Y-%m-%d %H:%M"),
        "samples": len(items),
        "holdout_accuracy": round(report.get("accuracy", 0.0), 4) if report else None,
        "holdout_n": report.get("n", 0) if report else 0,
        "face_fraction": FACE_FRACTION,
        "model_input": MODEL_INPUT,
        "device": name,
        "train_seconds": round(time.time() - t0),
    }
    export(net, args.out, meta)
    print(f"Saved {args.out / 'd20.onnx'} in {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
