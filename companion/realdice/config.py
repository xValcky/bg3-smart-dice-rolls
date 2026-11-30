"""App settings in config.ini next to the app (or the exe when frozen)."""

from __future__ import annotations

import configparser
import sys
from pathlib import Path


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


DEFAULTS: dict[str, dict[str, str]] = {
    "camera": {
        # webcam index (0, 1, ...) or a stream URL
        "source": "0",
        "width": "1280",
        "height": "720",
    },
    "roi": {"x": "0.0", "y": "0.0", "w": "1.0", "h": "1.0"},
    "motion": {
        "diff_threshold": "18",
        "throw_fraction": "0.004",
        "throw_frames": "3",
        "still_fraction": "0.0015",
        "settle_seconds": "0.6",
        "chroma_threshold": "22",
        "bright_threshold": "30",
        "dark_ratio": "0.6",
        "min_die_fraction": "0.002",
        "max_die_fraction": "0.25",
    },
    "ui": {
        "always_on_top": "true",
        "return_focus_to_game": "true",
    },
    "paths": {
        # where labelled crops and the trained model live (relative to the app folder);
        # install.ps1 points the installed exe at the sources' folders so both share them
        "data": "data",
        "model": "model",
    },
    "train": {
        # for the packaged exe: Python with torch and the companion's train.py
        # (filled in by install.ps1); from sources the running Python is used
        "python": "",
        "script": "",
    },
    "game": {
        # mod INI with the dice button position, relative to the app folder
        "mod_ini": "../real-dice-cam-mod.ini",
        # 0 = wait for the answer forever
        "roll_timeout_seconds": "0",
    },
}


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or app_dir() / "config.ini"
        self.cp = configparser.ConfigParser()
        self.cp.read_dict(DEFAULTS)
        if self.path.is_file():
            self.cp.read(self.path, encoding="utf-8-sig")  # PowerShell 5 writes a BOM
        else:
            self.save()

    def get(self, section: str, key: str) -> str:
        return self.cp.get(section, key)

    def getf(self, section: str, key: str) -> float:
        return self.cp.getfloat(section, key)

    def geti(self, section: str, key: str) -> int:
        return self.cp.getint(section, key)

    def getb(self, section: str, key: str) -> bool:
        return self.cp.getboolean(section, key)

    def set(self, section: str, key: str, value) -> None:
        if isinstance(value, bool):
            value = "true" if value else "false"
        self.cp.set(section, key, str(value))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            self.cp.write(f)

    def section(self, name: str) -> dict[str, str]:
        return dict(self.cp.items(name))

    def resolve(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else (app_dir() / p).resolve()
