"""Label link resolver examples.

Usage (from sarasa/):
    python -m llm.trainers.link_resolver.live
"""
import sys

from llm.trainers.common import live
from llm.trainers.link_resolver.train import SCHEMA, messages

KEYS = "number=that link  n=no link fits"


def order(examples):
    return examples


def show(inp, guess):
    live.show(f"Job: {inp['hint']}\nPage: {inp['title']}\n\n{inp['text'][:600]}\n")
    for i, link in enumerate(inp["links"]):
        live.show(f"[{i}] {link['url'][:80]}  {link['text'][:50]}")
    g = guess or {}
    live.show(f"\nGUESS: {g.get('choice')} - {g.get('reason')}")


def correct(key, inp, guess):
    if key == "n":
        choice = -1
    elif key.isdecimal() and int(key) < len(inp["links"]):
        choice = int(key)
    else:
        return None
    if guess and guess.get("choice") == choice:
        return guess
    reason = "No link fits." if choice == -1 else "This link opens the job's posting."
    return {"reason": reason, "choice": choice}


def check(answer, inp):
    choice = answer.get("choice")
    if type(choice) is not int or not -1 <= choice < len(inp["links"]):
        raise ValueError("choice must be a listed link number, or n")
    return {"reason": str(answer.get("reason", "")), "choice": choice}


if __name__ == "__main__":
    live.run("link_resolver", sys.modules[__name__])