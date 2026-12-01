"""Checks the model call log with a fake Ollama (no server needed)."""
import json
import os
import tempfile

from helper import Checker

c = Checker("calllog")
SENT = []


def fake_post(path, payload):
    SENT.append(payload)
    return {"message": {"content": '{"choice": 1}'}, "prompt_eval_count": 10, "eval_count": 5}


def call():
    msgs = [{"role": "system", "content": lc.prompt("link_picker")},
            {"role": "user", "content": "hi"}]
    return lc.chat("m", msgs, {})


def rows():
    if not os.path.exists(lc.CALL_LOG):
        return []
    with open(lc.CALL_LOG, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def t_import():
    global lc
    from poller import llm_client as lc
    lc._post = fake_post
    lc.CALL_LOG = os.path.join(tempfile.mkdtemp(), "calls.jsonl")   # keep the real log clean
    lc.LOG_CALLS = True


def t_logged():
    lc.context["email_id"] = "e1"
    call()
    r = rows()[-1]
    assert r["role"] == "link_picker" and r["email_id"] == "e1", r
    assert r["messages"][1]["content"] == "hi" and r["output"] == '{"choice": 1}'


def t_options():
    call()
    assert SENT[-1]["options"]["num_ctx"] == lc.NUM_CTX and SENT[-1]["truncate"] is False


def t_no_email():
    lc.context.clear()
    before = len(rows())
    call()
    assert len(rows()) == before, "a call outside the pipeline was logged"


def t_bad_path():
    lc.context["email_id"] = "e1"
    lc.CALL_LOG = tempfile.mkdtemp()   # a folder, so writing fails
    assert call() == '{"choice": 1}'
    lc.context.clear()


def t_too_long():
    def boom(*a):
        raise lc.ModelUnavailable("HTTP 400: request exceeds the available context size")
    lc._post = boom
    try:
        call()
    except lc.InputTooLong:
        return
    raise AssertionError("InputTooLong not raised")


for name, fn in [("modules import", t_import), ("call logged with role and email id", t_logged),
                 ("context size sent, truncation off", t_options),
                 ("self-tests are not logged", t_no_email),
                 ("log failure doesn't break the call", t_bad_path),
                 ("too-long input raises its own error", t_too_long)]:
    c.run(name, fn)
c.finish()