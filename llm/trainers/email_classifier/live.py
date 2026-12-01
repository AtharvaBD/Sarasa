"""Label email classifier examples.

Usage (from sarasa/):
    python -m llm.trainers.email_classifier.live
"""
import sys

from poller import classifier
from llm.trainers.common import live
from llm.trainers.email_classifier.train import SCHEMA, messages

LABELS = classifier.LABELS
KEYS = "  ".join(f"{i}={name}" for i, name in enumerate(LABELS, 1))
REASONS = {"job_posting": "Job opportunity.",
           "application_status": "Update on a job application.",
           "not_job": "Not a job opportunity."}
CONFIDENCE = 0.9   # every answer you confirm gets the same value


def order(examples):
    """Least confident guesses first."""
    return sorted(examples, key=lambda e: float((e["guess"] or {}).get("confidence") or 0))


def show(inp, guess):
    live.show(f"From: {inp.get('from_name')} <{inp.get('from_addr')}>\n"
              f"Subject: {inp.get('subject')}\n\n{(inp.get('body_text') or '')[:800]}")
    g = guess or {}
    live.show(f"\nGUESS: {g.get('label')} ({g.get('confidence')}) - {g.get('reason')}")


def correct(key, inp, guess):
    choices = {str(i): name for i, name in enumerate(LABELS, 1)}
    if key not in choices:
        return None
    label = choices[key]
    if guess and guess.get("label") == label:
        return guess
    return {"reason": REASONS.get(label, label), "label": label}


def check(answer, inp):
    if answer.get("label") not in LABELS:
        raise ValueError("no valid label; pick a number")
    return {"reason": str(answer.get("reason", "")), "label": answer["label"],
            "confidence": CONFIDENCE}


if __name__ == "__main__":
    live.run("email_classifier", sys.modules[__name__])