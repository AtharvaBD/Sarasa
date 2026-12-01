"""Link resolver: model input and scoring.

Usage (from sarasa/):
    python -m llm.trainers.link_resolver.train
"""
import sys

from poller import linkresolver
from llm.trainers.common import train

SCHEMA = linkresolver.PICK_SCHEMA


def messages(inp):
    user = linkresolver.build_message(inp["hint"], inp["title"], inp["text"], inp["links"])
    return [{"role": "system", "content": linkresolver.PICK_PROMPT},
            {"role": "user", "content": user}]


def score(pred, truth):
    return float(pred.get("choice") == truth["choice"])


def guard(pred, truth):
    return None


if __name__ == "__main__":
    train.run("link_resolver", sys.modules[__name__])