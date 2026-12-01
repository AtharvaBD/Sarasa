"""Checks the trainers offline (no GPU or Ollama needed)."""
import builtins
import contextlib
import importlib
import io
import json
import tempfile
from pathlib import Path

from helper import Checker

c = Checker("llm")
ROLES = ["email_classifier", "job_extractor", "link_resolver"]
EMAIL = {"from_name": "A", "from_addr": "a@x.com", "subject": "Intern role", "received_at": "2026-12-01",
         "body_text": "We are hiring.", "urls": []}


def mod(name):
    return importlib.import_module(f"llm.trainers.{name}")


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


def t_import():
    global data, live, train, switch, lora
    data, live, train, switch, lora = (mod(f"common.{n}") for n in
                                       ("data", "live", "train", "switch", "lora"))
    tmp = Path(tempfile.mkdtemp())           # keep real data and config untouched
    data.TRAIN_DIR, data.CALL_LOG = tmp / "training", tmp / "calls.jsonl"
    cfg = tmp / "config.json"
    cfg.write_text(switch.CONFIG.read_text())
    switch.CONFIG = cfg


def t_roles():
    found = sorted(p.name for p in data.SPEC_DIR.iterdir() if p.is_dir())
    assert set(ROLES) <= set(found), found
    for role in found:   # roles you add later are checked too
        sp = data.spec(role)
        assert sp["config_section"] in train.config.cfg
        t, lv = mod(f"{role}.train"), mod(f"{role}.live")
        assert all(hasattr(t, n) for n in ("SCHEMA", "messages", "score", "guard"))
        assert all(hasattr(lv, n) for n in ("KEYS", "order", "show", "correct", "check"))


def t_log():
    for eid, out in (("e1", '{"label": "not_job"}'), ("e1", '{"label": "job_posting"}'), ("e2", "junk")):
        data.append_jsonl(data.CALL_LOG, {"role": "classifier", "email_id": eid, "input": EMAIL, "output": out})
    data.append_jsonl(data.CALL_LOG, {"role": "classifier", "email_id": "old", "output": "{}"})
    ex = data.logged_examples(data.spec("email_classifier"))
    assert [e["id"] for e in ex] == ["e1", "e2"], ex
    assert ex[0]["guess"]["label"] == "job_posting" and ex[1]["guess"] is None


def t_live():
    keys = iter(["", "", "3"])   # accept e1, then: accept e2's missing guess (refused), correct it
    real, builtins.input = builtins.input, lambda *a: next(keys)
    try:
        lv = mod("email_classifier.live")
        lv.order = lambda ex: ex
        with quiet():
            live.run("email_classifier", lv, ["--limit", "1"])
            keys = iter(["", "3"])
            live.run("email_classifier", lv, [])
    finally:
        builtins.input = real
    got = {r["id"]: r["answer"]["label"] for r in data.labels("email_classifier")}
    assert got == {"e1": "job_posting", "e2": "not_job"}, got


def t_split():
    rows = [{"email_id": f"m{i}"} for i in range(500)]
    train_rows, test_rows = data.split(rows)
    assert data.split(rows)[1] == test_rows and 60 < len(test_rows) < 140


def t_classifier_score():
    t = mod("email_classifier.train")
    weak = {"label": "not_job", "confidence": 0.2}
    assert t.score(weak, {"label": "not_job"}) == 0 and t.guard(weak, {"label": "job_posting"}) == 1
    assert "We are hiring." in t.messages(EMAIL)[1]["content"]


def t_extractor():
    t, lv = mod("job_extractor.train"), mod("job_extractor.live")
    job = {"company": "Acme", "job_title": "SWE Intern", "required_skills": ["Python"]}
    truth = lv.check({"jobs": [job]}, {})
    assert list(truth["jobs"][0]) == list(lv.PROPS)
    assert t.score(truth, truth) == 1.0
    assert t.score({"jobs": []}, truth) == 0 and t.score({}, {"jobs": []}) == 0
    assert t.score({"jobs": truth["jobs"] * 2}, truth) == 0.5
    for bad in ({"jobs": [{"compny": "x"}]}, {"jobs": [{"link_index": "1"}]}, {"job": []}):
        try:
            lv.check(bad, {})
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")


def t_resolver():
    lv = mod("link_resolver.live")
    inp = {"hint": "h", "title": "t", "text": "x", "links": [{"url": "https://a.com", "text": "Apply"}]}
    assert lv.check(lv.correct("n", inp, None), inp)["choice"] == -1
    assert lv.correct("0", inp, None)["choice"] == 0 and lv.correct("7", inp, None) is None
    assert "https://a.com" in mod("link_resolver.train").messages(inp)[1]["content"]


def t_switch():
    for section in ("classifier", "extractor", "resolver"):
        switch.set_model(section, f"new-{section}")
        cfg = json.loads(switch.CONFIG.read_text())
        assert cfg[section]["model"] == f"new-{section}" and cfg["model"]["base_url"]


def t_encode():
    class Tok:
        def apply_chat_template(self, m, tokenize, add_generation_prompt=False):
            return "".join(x["content"] for x in m)

        def __call__(self, text, add_special_tokens):
            return {"input_ids": list(range(len(text)))}

    msgs = [{"content": "abc"}, {"content": "de"}]
    assert lora.encode(Tok(), msgs, 10)["labels"] == [-100, -100, -100, 3, 4]
    assert lora.encode(Tok(), msgs, 4) is None


def t_train_flow():
    role, task = "email_classifier", mod("email_classifier.train")
    for i in range(60):
        data.save_label(role, {"id": f"x{i}", "email_id": f"x{i}", "input": EMAIL, "guess": None},
                        {"reason": "r", "label": "job_posting", "confidence": 0.9})
    seen = []

    def fake_ollama(*args):
        seen.append(args[0])
        return "FROM /old/blob\nTEMPLATE x\n" if args[0] == "show" else "NAME\n"

    class Done:
        returncode = 0

    def fake_run(cmd, **kw):
        out = Path(cmd[-1]) / "merged_gguf"
        out.mkdir()
        (out / "m.Q4_K_M.gguf").write_text("x")
        return Done()

    old = train.config.cfg["classifier"]["model"]
    train._ollama, train.subprocess.run, real = fake_ollama, fake_run, train.subprocess.run
    train.data.predict = lambda model, t, inp: {
        "label": "job_posting" if model.startswith("sarasa-") else "not_job", "confidence": 0.9}
    try:
        with quiet():
            train.run(role, task, ["--force"])
    finally:
        train.subprocess.run = real
    assert "create" in seen
    assert train.config.cfg["classifier"]["model"].startswith("sarasa-email_classifier:"), old
    run_dir = next((data.role_dir(role) / "runs").iterdir())
    text = (run_dir / "Modelfile").read_text()
    assert text.startswith("FROM /") and "/old/blob" not in text and "TEMPLATE x" in text
    assert not (run_dir / "merged_gguf").exists()
    assert data.read_jsonl(data.role_dir(role) / "runs.jsonl")[-1]["switched"]


def t_gate():
    assert not train.better((0.9, 0.8), (0.8, 0.9)) and not train.better((0.8, None), (0.8, None))
    assert train.better((0.9, 1.0), (0.8, 1.0))


for name, fn in [("modules import", t_import), ("every role has spec, live and train", t_roles),
                 ("call log -> examples", t_log), ("labeling loop saves answers", t_live),
                 ("test split is fixed", t_split), ("classifier scoring", t_classifier_score),
                 ("extractor checks and scoring", t_extractor), ("resolver labeling", t_resolver),
                 ("switch edits only the role's model", t_switch), ("only the answer is trained on", t_encode),
                 ("switch rule", t_gate), ("train flow (GPU and Ollama faked)", t_train_flow)]:
    c.run(name, fn)
c.finish()