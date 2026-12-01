"""Loads config.json and resolves all paths relative to the project root (sarasa/)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_CONFIG_FILE = Path(__file__).with_name("config.json")

with open(_CONFIG_FILE, encoding="utf-8") as f:
    cfg = json.load(f)


def path(name):
    """Absolute path for an entry in cfg['paths']. Creates the parent folder if needed."""
    p = ROOT / cfg["paths"][name]
    p.parent.mkdir(parents=True, exist_ok=True)
    return str(p)