"""Loads scraper/companies.json."""
import json
from pathlib import Path

PATH = Path(__file__).with_name("companies.json")


def load():
    with PATH.open(encoding="utf-8") as f:
        return json.load(f)