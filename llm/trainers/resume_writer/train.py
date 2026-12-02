"""Scoring and the switch rule for resume_writer. The shared loop is llm/trainers/common/train.py.

Run:  python -m llm.trainers.resume_writer.train
"""
import re
import sys

from llm.trainers.common import train as trainer
from resumegenerator import core
from resumegenerator.core import SCHEMA, messages   # the shared loop reads task.SCHEMA and task.messages


def _list(x):
    return x if isinstance(x, list) else []


def _words(text):
    return set(re.findall(r"[a-z0-9+#.]{2,}", text.lower()))


def _overlap(a, b):
    """F1 between two sets (0 to 1)."""
    hit = len(a & b)
    return 0.0 if not hit else 2 * hit / (len(a) + len(b))


def _skills(resume):
    found = set()
    for group in _list(resume.get("skills")):
        if isinstance(group, dict):
            found |= {str(x).lower() for x in _list(group.get("items"))}
    return found


def _bullets(resume):
    items = _list(resume.get("experience")) + _list(resume.get("projects"))
    return " ".join(str(b) for i in items if isinstance(i, dict) for b in _list(i.get("bullets")))


def score(pred, answer):
    """Overlap with your labeled resume: 40% skills, 60% bullet wording."""
    p = pred.get("resume") if isinstance(pred.get("resume"), dict) else {}
    g = answer.get("resume") if isinstance(answer.get("resume"), dict) else {}
    return 0.4 * _overlap(_skills(p), _skills(g)) + 0.6 * _overlap(_words(_bullets(p)), _words(_bullets(g)))


def guard(pred, answer):
    """1.0 if the model made up no employer, school, project or skill (checked against your
    profile), else 0.0. None if there is no profile to check against. A new model can't switch
    in if it invents more than the current one."""
    try:
        profile = core.load_profile()
    except (OSError, ValueError):
        return None
    return 0.0 if core.guard(profile, pred) else 1.0


if __name__ == "__main__":
    trainer.run("resume_writer", sys.modules[__name__])