"""Checks classifier logic with a fake model, so Ollama doesn't need to be running."""
import json
import tempfile
from pathlib import Path

from helper import Checker

c = Checker("classifier")
EMAIL = {"id": "e1", "from_name": "A", "from_addr": "a@b.com", "subject": "S",
         "received_at": "2026-10-08", "body_text": "hello", "urls": [{"url": "https://x.com"}]}


def fake(*replies):
    """Make llm_client.chat return the given replies in order."""
    it = iter(replies)
    def _chat(model, messages, schema):
        return next(it)
    return _chat


def reply(label, conf, reason="r"):
    return json.dumps({"reason": reason, "label": label, "confidence": conf})


def t_import():
    global cl, lc
    from poller import classifier as cl, llm_client as lc


def t_prompt():
    assert "job_posting" in cl.SYSTEM_PROMPT and len(cl.SYSTEM_PROMPT) > 500


def t_job():
    lc.chat = fake(reply("job_posting", 0.95))
    r = cl.classify(EMAIL)
    assert r["label"] == "job_posting" and not r["needs_review"] and cl.is_job_related(r)


def t_not_job():
    lc.chat = fake(reply("not_job", 0.9))
    r = cl.classify(EMAIL)
    assert r["label"] == "not_job" and not cl.is_job_related(r)


def t_unsure():
    lc.chat = fake(reply("not_job", 0.3))
    r = cl.classify(EMAIL)
    assert r["label"] == "unsure" and r["needs_review"] and cl.is_job_related(r)


def t_retry():
    lc.chat = fake("garbage with no json", reply("job_posting", 0.9))
    assert cl.classify(EMAIL)["label"] == "job_posting"


def t_give_up():
    lc.chat = fake(*["nope"] * cl.ATTEMPTS)
    r = cl.classify(EMAIL)
    assert r["label"] == "unsure" and r["needs_review"]


def t_bad_label():
    lc.chat = fake(reply("spam", 0.9), reply("not_job", 0.9))
    assert cl.classify(EMAIL)["label"] == "not_job"


def t_clamp():
    lc.chat = fake(reply("job_posting", 7))
    assert cl.classify(EMAIL)["confidence"] == 1.0


def t_think_tags():
    lc.chat = fake("<think>hmm</think>" + reply("job_posting", 0.8))
    assert cl.classify(EMAIL)["label"] == "job_posting"


def t_down_propagates():
    def boom(*a):
        raise lc.ModelUnavailable("down")
    lc.chat = boom
    try:
        cl.classify(EMAIL)
    except lc.ModelUnavailable:
        return
    raise AssertionError("ModelUnavailable was swallowed")


def t_log():
    with tempfile.TemporaryDirectory() as d:
        p = str(Path(d) / "log.jsonl")
        cl.log_result(EMAIL, {"label": "not_job", "confidence": 0.9, "reason": "x"}, p)
        row = json.loads(Path(p).read_text().splitlines()[0])
        assert row["id"] == "e1" and row["label"] == "not_job"


for name, fn in [("modules import", t_import), ("prompt file loads", t_prompt),
                 ("job email -> job_posting", t_job), ("non-job -> not_job", t_not_job),
                 ("low-confidence not_job -> unsure", t_unsure),
                 ("retries after bad output", t_retry), ("gives up -> unsure", t_give_up),
                 ("invalid label rejected", t_bad_label), ("confidence clamped to 0-1", t_clamp),
                 ("<think> blocks ignored", t_think_tags),
                 ("model-down error propagates", t_down_propagates),
                 ("verdict written to log", t_log)]:
    c.run(name, fn)
c.finish()