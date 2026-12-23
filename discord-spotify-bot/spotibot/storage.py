"""Tiny JSON file storage, written atomically."""

import json
import os
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def save_json(path: Path, value, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600 if private else 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=2)
    os.replace(tmp, path)


class Settings:
    DEFAULTS = {
        "volume": 60,
        "filter": "off",
        "announce": True,
        "party": False,
        "autojoin": False,
        "text_channels": {},  # guild id -> channel for song announcements
    }

    def __init__(self, path: Path = DATA_DIR / "settings.json"):
        self.path = path
        self.values = {**self.DEFAULTS, "text_channels": {}, **load_json(path, {})}

    def __getitem__(self, key):
        return self.values[key]

    def __setitem__(self, key, value):
        self.values[key] = value
        save_json(self.path, self.values)
