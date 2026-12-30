"""Label the cover-letter model's guesses: Enter accepts, e edits the JSON in your editor.

Run:  python -m llm.trainers.cover_letter_writer.live
"""
import sys

from coverlettergenerator import core
from coverlettergenerator.core import SCHEMA, messages   # the shared loop reads task.messages
from llm.trainers.common import live as labeler
from resumegenerator import core as resume

KEYS = "e=edit"
EMPTY = {"paragraphs": [""], "suggestions": []}


def order(examples):
    """Usable guesses first."""
    return sorted(examples, key=lambda e: (e["guess"] is None, str(e["id"])))


def show(inp, guess):
    labeler.show("\n".join(inp.split(resume.MARK)[0].splitlines()[:3]))
    try:
        out = core.normalize(guess)
    except ValueError:
        print("\nThe model gave no usable answer. Press e to write one.")
        return
    for paragraph in out["paragraphs"]:
        labeler.show(f"\n{paragraph}")
    for s in out["suggestions"]:
        labeler.show(f"Idea ({s['type']}): {s['text']}")


def check(answer, inp):
    """The label to save, or ValueError. Refuses letters the guard flags, apart from length
    and wording warnings, so invented facts don't reach training."""
    out = core.normalize(answer)
    problems = core.guard(resume.load_profile(), out, inp.split(resume.MARK)[0])
    serious = [p for p in problems if p.startswith(("number", "skill", "placeholder"))]
    if serious:
        raise ValueError("; ".join(serious[:3]) + " (press e and remove it)")
    return out


def correct(key, inp, guess):
    if key != "e":
        return None
    return labeler.edit_json(guess or EMPTY, lambda a: check(a, inp))


if __name__ == "__main__":
    labeler.run("cover_letter_writer", sys.modules[__name__])