"""Email classifier: model input and scoring.

Usage (from sarasa/):
    python -m llm.trainers.email_classifier.train
"""
import sys

from poller import classifier
from llm.trainers.common import train

SCHEMA = classifier.SCHEMA


def messages(inp):
    return [{"role": "system", "content": classifier.SYSTEM_PROMPT},
            {"role": "user", "content": classifier.build_user_message(inp)}]


def _label(pred):
    """The label the pipeline would act on."""
    try:
        weak = float(pred.get("confidence", 0)) < classifier.MIN_CONFIDENCE
    except (TypeError, ValueError):
        weak = True
    label = pred.get("label")
    return "unsure" if label == "not_job" and weak else label


def score(pred, truth):
    return float(_label(pred) == truth["label"])


def guard(pred, truth):
    """Must not get worse: the share of job mail that still gets through."""
    return None if truth["label"] == "not_job" else float(_label(pred) != "not_job")


if __name__ == "__main__":
    train.run("email_classifier", sys.modules[__name__])