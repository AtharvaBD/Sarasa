"""Job extractor: model input and scoring.

Usage (from sarasa/):
    python -m llm.trainers.job_extractor.train
"""
import re
import sys
from collections import Counter

from poller import extractor
from llm.trainers.common import train

SCHEMA = extractor.SCHEMA
FIELDS = extractor.TEXT_FIELDS + extractor.LIST_FIELDS


def messages(inp):
    user = extractor._message(inp["kind"], inp["meta"], inp["text"], inp["links"], inp["hint"])
    return [{"role": "system", "content": extractor.SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def _words(value):
    if isinstance(value, list):
        value = " ".join(map(str, value))
    return Counter(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _overlap(a, b):
    """Word-level F1, or None when both sides are empty."""
    a, b = _words(a), _words(b)
    if not a and not b:
        return None
    return 2 * sum((a & b).values()) / (sum(a.values()) + sum(b.values()))


def _job_score(pred, truth):
    parts = [s for f in FIELDS if (s := _overlap(pred.get(f), truth.get(f))) is not None]
    parts += [float(pred.get(f) == truth.get(f)) for f in ("is_full_jd", "link_index")]
    return sum(parts) / len(parts)


def score(pred, truth):
    """Each expected job is matched by title; missing and invented jobs score zero."""
    jobs = pred.get("jobs")
    got = [j for j in jobs if isinstance(j, dict)] if isinstance(jobs, list) else []
    want = truth["jobs"]
    if not got and not want:
        return float(isinstance(jobs, list))
    total, left = 0.0, list(got)
    for t in want:
        if not left:
            break
        best = max(left, key=lambda p: _overlap(p.get("job_title"), t.get("job_title")) or 0)
        left.remove(best)
        total += _job_score(best, t)
    return total / max(len(got), len(want))


def guard(pred, truth):
    return None


if __name__ == "__main__":
    train.run("job_extractor", sys.modules[__name__])