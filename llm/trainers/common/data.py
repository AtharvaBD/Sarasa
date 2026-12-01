"""Each role's spec, logged examples, labels and train/test split."""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from poller import config, llm_client

SPEC_DIR = config.ROOT / "llm" / "models"
TRAIN_DIR = config.ROOT / config.cfg["paths"]["training_dir"]
CALL_LOG = Path(config.path("call_log"))
TEST_PERCENT = config.cfg["training"]["test_percent"]


def spec(role):
    return json.loads((SPEC_DIR / role / "spec.json").read_text(encoding="utf-8"))


def role_dir(role):
    d = TRAIN_DIR / role
    d.mkdir(parents=True, exist_ok=True)
    return d


def read_jsonl(path):
    if not path.exists():
        return []
    rows = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass   # blank or half-written line
    return rows


def append_jsonl(path, row):
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _hash(text):
    return hashlib.sha1(text.encode()).hexdigest()


def logged_examples(sp):
    """Examples for one role from the call log: {id, email_id, input, guess}. Latest call wins."""
    out = {}
    for r in read_jsonl(CALL_LOG):
        if r.get("role") != sp["log_role"] or not r.get("input"):
            continue
        try:
            guess = llm_client.parse_json(r["output"])
        except ValueError:
            guess = None
        guess = guess if isinstance(guess, dict) else None
        key = (r["email_id"] if sp["one_per_email"]
               else _hash(json.dumps(r["input"], sort_keys=True)))
        out[key] = {"id": key, "email_id": r["email_id"], "input": r["input"], "guess": guess}
    return list(out.values())


def labels(role):
    """Your labeled examples. Relabeling an id replaces the older answer."""
    return list({r["id"]: r for r in read_jsonl(role_dir(role) / "labels.jsonl")}.values())


def save_label(role, example, answer):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    append_jsonl(role_dir(role) / "labels.jsonl", {**example, "answer": answer, "labeled_at": now})


def split(rows):
    """(train, test). Decided by email id, so the test set stays fixed and an email never
    ends up on both sides."""
    train, test = [], []
    for r in rows:
        is_test = int(_hash(str(r["email_id"])), 16) % 100 < TEST_PERCENT
        (test if is_test else train).append(r)
    return train, test


def predict(model, task, inp):
    """One model's answer as a dict, or None if it gave nothing usable. Not logged."""
    try:
        reply = llm_client.parse_json(llm_client.chat(model, task.messages(inp), task.SCHEMA))
    except (ValueError, llm_client.InputTooLong):
        return None
    return reply if isinstance(reply, dict) else None