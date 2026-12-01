"""Label job extractor examples. Corrections open in your editor.

Usage (from sarasa/):
    python -m llm.trainers.job_extractor.live
"""
import json
import sys

from llm.trainers.common import live
from llm.trainers.job_extractor.train import SCHEMA, messages

KEYS = "e=edit"
PROPS = SCHEMA["properties"]["jobs"]["items"]["properties"]
TYPES = {"string": str, "boolean": bool, "integer": int, "array": list}
EMPTY = {"string": "", "boolean": False, "integer": -1, "array": []}


def order(examples):
    return examples


def show(inp, guess):
    live.show(f"[{inp['kind']}]\n{inp['meta']}\n\n{inp['text'][:1500]}\n")
    for i, link in enumerate(inp["links"]):
        live.show(f"[{i}] {link['url'][:80]}  {link.get('text', '')[:50]}")
    live.show("\nGUESS:\n" + json.dumps(guess, indent=2, ensure_ascii=False))


def correct(key, inp, guess):
    if key != "e":
        return None
    # With no jobs to start from, offer a blank one. For "no jobs here", leave "jobs": []
    start = guess if guess and guess.get("jobs") else {
        "jobs": [{name: EMPTY[p["type"]] for name, p in PROPS.items()}]}
    return live.edit_json(start, lambda a: check(a, inp))


def check(answer, inp):
    jobs = answer.get("jobs") if isinstance(answer, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
        raise ValueError('expected {"jobs": [ {...}, ... ]}')
    clean = []
    for job in jobs:
        unknown = set(job) - set(PROPS)
        if unknown:
            raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
        row = {}
        for name, p in PROPS.items():   # same field order as the model's output
            value = job.get(name)
            value = EMPTY[p["type"]] if value is None else value
            if type(value) is not TYPES[p["type"]]:
                raise ValueError(f"{name} must be of type {p['type']}")
            row[name] = value
        clean.append(row)
    return {"jobs": clean}


if __name__ == "__main__":
    live.run("job_extractor", sys.modules[__name__])