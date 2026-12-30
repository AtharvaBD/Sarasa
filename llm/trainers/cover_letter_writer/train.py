"""Scoring and the switch rule for cover_letter_writer. The shared loop is llm/trainers/common/train.py.

Reads the PDFs in corrected_cover_letter/ first, then trains once you have 40.

Run:  python -m llm.trainers.cover_letter_writer.train
"""
import re
import sys

from coverlettergenerator import core
from coverlettergenerator.core import SCHEMA, messages   # the shared loop reads task.SCHEMA and task.messages
from llm.trainers.common import train as trainer
from llm.trainers.cover_letter_writer import pdf_labels
from resumegenerator import core as resume


def _words(answer):
    return set(re.findall(r"[a-z0-9+#.]{2,}", " ".join(map(str, answer.get("paragraphs") or [])).lower()))


def score(pred, answer):
    """Word overlap (F1) with your corrected letter."""
    a, b = _words(pred), _words(answer)
    hit = len(a & b)
    return 0.0 if not hit else 2 * hit / (len(a) + len(b))


def guard(pred, answer):
    """1.0 if no invented numbers, job-only skills or blanks, else 0.0. The job isn't passed in
    here, so numbers and skills are checked against your profile and your corrected letter."""
    try:
        profile = resume.load_profile()
        out = core.normalize(pred)
    except (OSError, ValueError):
        return 0.0
    problems = core.guard(profile, out, " ".join(answer.get("paragraphs") or []))
    return 0.0 if any(p.startswith(("number", "placeholder")) for p in problems) else 1.0


if __name__ == "__main__":
    args = sys.argv[1:]
    total = pdf_labels.run()
    if not any(a.startswith("--compare") for a in args):
        if total < pdf_labels.NEEDED and "--force" not in args:
            sys.exit(f"Not training yet: {total} of {pdf_labels.NEEDED}. (--force trains anyway.)")
        args.append("--force")
    trainer.run("cover_letter_writer", sys.modules[__name__], args)