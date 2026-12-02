"""Label the resume model's guesses: Enter accepts, e edits the JSON in your editor.

Run:  python -m llm.trainers.resume_writer.live
"""
import sys

from llm.trainers.common import live as labeler
from resumegenerator import core
from resumegenerator.core import SCHEMA, messages   # the shared loop reads task.messages

KEYS = "e=edit"
EMPTY = {"resume": {"summary": "", "skills": [], "experience": [], "projects": []},
         "cover_letter": "", "suggestions": []}


def order(examples):
    """Usable guesses first."""
    return sorted(examples, key=lambda e: (e["guess"] is None, str(e["id"])))


def show(inp, guess):
    labeler.show("\n".join(inp.split(core.MARK)[0].splitlines()[:3]))
    try:
        out = core.normalize(guess)
    except ValueError:
        print("\nThe model gave no usable answer. Press e to write one.")
        return
    r = out["resume"]
    labeler.show(f"\n{r.get('summary', '')}")
    for group in r.get("skills") or []:
        if isinstance(group, dict):
            labeler.show(f"{group.get('category', '')}: {', '.join(map(str, group.get('items') or []))}")
    for item in (r.get("experience") or []) + (r.get("projects") or []):
        if isinstance(item, dict):
            labeler.show(f"- {item.get('company') or item.get('name')}")
            for b in item.get("bullets") or []:
                labeler.show(f"    * {b}")
    if out["cover_letter"]:
        labeler.show("\nCover letter:\n" + out["cover_letter"])
    for s in out["suggestions"]:
        labeler.show(f"Idea ({s['type']}): {s['text']}")


def check(answer, inp):
    """The label to save, or ValueError. Refuses a resume with no content or with anything
    that is not in your profile, so bad examples never reach training."""
    out = core.normalize(answer)
    if not (out["resume"].get("experience") or out["resume"].get("projects")):
        raise ValueError("the resume has no experience or projects")
    try:
        problems = core.guard(core.load_profile(), out)
    except (OSError, ValueError):
        problems = []
    if problems:
        raise ValueError("; ".join(problems[:3]) + " (press e and remove it)")
    return out


def correct(key, inp, guess):
    if key != "e":
        return None
    return labeler.edit_json(guess or EMPTY, lambda a: check(a, inp))


if __name__ == "__main__":
    labeler.run("resume_writer", sys.modules[__name__])