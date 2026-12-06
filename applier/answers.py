"""Decide what to put in each field. Facts come only from profile.json and your answer bank."""
import difflib
import json
import os
import re
from pathlib import Path
import math

import requests

SYS = Path(__file__).resolve().parent.parent / "systemdata"
BANK = SYS / "answers.json"

# Questions that are legal, personal or high-stakes. Never guessed: only your saved answer is used.
SENSITIVE = re.compile(
    r"authori[sz]|sponsor|\bvisa\b|citizen|work permit|veteran|disabilit|gender|\brace\b|racial|ethnic|hispanic|latino"
    r"|sexual|transgender|pronoun|salary|compensation|pay expect|criminal|convict|felony|background check|clearance"
    r"|birth|\bssn\b|social security|agree|certify|acknowledge|consent|terms|privacy|signature|relocat"
    r"|start date|notice period|years of experience|how many years|\bage\b|18 years", re.I)


def norm(s):
    s = re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return re.sub(r"\b(required|optional)\b", "", s).strip()


def load_bank():
    try:
        return json.loads(BANK.read_text())
    except Exception:
        return {}


def save_bank(bank):
    BANK.parent.mkdir(parents=True, exist_ok=True)
    tmp = BANK.with_suffix(".tmp")
    tmp.write_text(json.dumps(bank, indent=2, ensure_ascii=False))
    os.replace(tmp, BANK)


OTHER_DOC = re.compile(r"transcript|portfolio|sample|reference|recommend|certificate|photo|passport|\bid\b|licen[sc]e|writing|essay|statement", re.I)


def embed(text, cfg):
    model = (cfg.get("ranker") or {}).get("embed_model") or "nomic-embed-text"
    try:
        r = requests.post(_host() + "/api/embed", json={"model": model, "input": text}, timeout=60)
        return r.json()["embeddings"][0]
    except Exception:
        return None


def _cos(a, b):
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


def _vectors(keys, cfg):
    path = SYS / "answers_vec.json"
    try:
        cache = json.loads(path.read_text())
    except Exception:
        cache = {}
    new = False
    for k in keys:
        if k not in cache:
            v = embed(k, cfg)
            if v:
                cache[k], new = v, True
    if new:
        path.write_text(json.dumps(cache))
    return cache


def _topics(text):
    return {m.group(0).lower() for m in SENSITIVE.finditer(text)}


def bank_match(bank, key, cfg):
    """Return (answer, matched_question, exact). Similar wording matches by meaning, with a stricter rule
    for legal/personal questions: higher score AND the same topic words."""
    if not key or not bank:
        return None, None, False
    if key in bank:
        return bank[key], key, True
    q = embed(key, cfg)
    if not q:
        close = difflib.get_close_matches(key, list(bank), n=1, cutoff=0.92)
        return (bank[close[0]], close[0], False) if close else (None, None, False)
    vecs = _vectors(list(bank), cfg)
    best, score = None, 0.0
    for k, v in vecs.items():
        if k in bank:
            s = _cos(q, v)
            if s > score:
                best, score = k, s
    if best is None:
        return None, None, False
    th = (cfg.get("applier") or {}).get("match") or {}
    sensitive = bool(SENSITIVE.search(key) or SENSITIVE.search(best))
    if score < (th.get("sensitive", 0.93) if sensitive else th.get("normal", 0.86)):
        return None, None, False
    if sensitive and _topics(key) != _topics(best):
        return None, None, False
    return bank[best], f"{best} ({score:.2f})", False

def contact(p, *needles):
    for k, v in (p.get("contact") or {}).items():
        if any(n in k.lower() or n in str(v).lower() for n in needles):
            return str(v)
    return None


def _first(p):
    return (p.get("name") or "").split()[0] or None


def _last(p):
    parts = (p.get("name") or "").split()
    return parts[-1] if len(parts) > 1 else None


def _school(p):
    edu = p.get("education") or []
    return edu[0].get("school") if edu else None


RULES = [
    (r"^(legal )?first name|^given name", _first),
    (r"^(legal )?(last|family) name|^surname", _last),
    (r"^(full |legal |your )?name$", lambda p: p.get("name")),
    (r"e ?mail", lambda p: contact(p, "email", "@")),
    (r"phone|mobile", lambda p: contact(p, "phone", "mobile")),
    (r"linkedin", lambda p: contact(p, "linkedin")),
    (r"github", lambda p: contact(p, "github")),
    (r"^(personal )?(website|site|url)|portfolio", lambda p: contact(p, "site", "website", "portfolio")),
    (r"^(school|university|college)", _school),
]


def _pick(opts, v):
    s = str(v).strip().lower()
    m = {o.strip().lower(): o for o in opts}
    if s in m:
        return m[s]
    starts = [o for o in opts if s and o.strip().lower().startswith((s + " ", s + ","))]
    if len(starts) == 1:
        return starts[0]
    close = difflib.get_close_matches(s, list(m), n=1, cutoff=0.85)
    return m[close[0]] if close else None


def fit(f, v):
    """Turn a value into something this field can hold, or None if it can't."""
    t, opts = f["type"], f.get("options") or []
    if t in ("radio", "select"):
        return _pick(opts, v)
    if t == "checkboxes":
        got = [_pick(opts, x) for x in (v if isinstance(v, list) else [v])]
        return got if all(got) else None
    if t == "checkbox":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "yes", "1")
    return None if isinstance(v, (list, dict)) else str(v)


def _host():
    h = os.environ.get("OLLAMA_HOST", "http://localhost:11434").replace("0.0.0.0", "localhost")
    return h if h.startswith("http") else "http://" + h


def ask_model(f, ctx):
    """Draft an answer from the profile only. Returns {answer, confident, reason} or None."""
    cfg = ctx["cfg"].get("applier", {})
    model = cfg.get("model") or ctx["cfg"].get("resume_writer", {}).get("model")
    if not model:
        return None
    opts = f.get("options") or []
    system = (
        "You answer one job-application question for the applicant. Use ONLY facts in PROFILE. "
        "Never invent employers, dates, numbers, degrees, skills or authorizations. If PROFILE does not fully "
        "support an answer, set confident to false. If OPTIONS is not empty, answer must be exactly one option. "
        'Reply with JSON only: {"answer": string, "confident": boolean, "reason": string}')
    user = (f"PROFILE:\n{json.dumps(ctx['profile'], ensure_ascii=False)}\n\nJOB:\n{ctx['job_text'][:3000]}\n\n"
            f"QUESTION: {f['label']}\nOPTIONS: {json.dumps(opts)}")
    try:
        r = requests.post(_host() + "/api/chat", timeout=300, json={
            "model": model, "stream": False, "format": "json",
            "options": {"temperature": 0.2, "num_ctx": 8192},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        data = json.loads(r.json()["message"]["content"])
        ans = str(data.get("answer") or "").strip()
    except Exception:
        return None
    if not ans:
        return None
    if opts:
        ans = fit(f, ans)
        if ans is None:
            return None
    known = set(re.findall(r"\d+", json.dumps(ctx["profile"]) + ctx["job_text"]))
    grounded = not (set(re.findall(r"\d+", ans)) - known)       # any number must come from the profile or the job
    return {"answer": ans, "confident": bool(data.get("confident")) and grounded, "reason": str(data.get("reason") or "")}


def decide(f, ctx):
    """Set f['answer'], f['source'], f['state'] (ok | review | ask | blank | user) and f['reason']."""
    f.update(answer=None, source="", state="blank", reason="", suggestion=None, fuzzy=False)
    key, t, req = norm(f["label"]), f["type"], f["required"]
    if f.get("current") not in ("", None, False, []):
        f.update(answer=f["current"], source="page", state="user", reason="Already filled on the page")
        return

    def ask(why):
        f.update(state="ask" if req else "blank", reason=why)

    if t == "file":
        kind = "cover" if "cover" in key else "resume" if re.search(r"resume|\bcv\b", key) else None
        if not kind and ctx.get("one_file") and not OTHER_DOC.search(key):
            kind = "resume"                       # the only upload on the page and nothing says otherwise
        if kind and ctx["files"].get(kind):
            f.update(answer=kind, source="file", state="ok", reason=f"Your generated {kind}")
        else:
            ask(f"No generated {kind or 'file'} for this job" if kind else "I can't tell what file this wants")
        return
    if not key and not f.get("options"):
        ask("This field has no label I can read")
        return

    hit, via, exact = bank_match(ctx["bank"], key, ctx["cfg"])
    if hit is not None:
        v = fit(f, hit)
        if v is not None:
            f.update(answer=v, source="bank", state="ok" if exact else "review", fuzzy=not exact,
                     reason="From your saved answers" if exact else f"Reused your answer to a similar question: {via}. Check it")
            return
    if SENSITIVE.search(key + " " + " ".join(f.get("options") or [])):
        ask("Legal or personal question. I never guess these")
        return
    for pattern, getter in RULES:
        if re.search(pattern, key) or (t == "email" and "mail" in pattern) or (t == "tel" and "phone" in pattern):
            v = getter(ctx["profile"])
            v = fit(f, v) if v else None
            if v is not None:
                f.update(answer=v, source="profile", state="ok", reason="From your profile")
                return
    if not req:
        f["reason"] = "Optional and not in your profile, so left blank"
        return
    if t in ("text", "textarea", "select", "radio"):
        m = ask_model(f, ctx)
        if m and m["confident"]:
            f.update(answer=m["answer"], source="model", state="review", reason="Drafted by the model from your profile. Check it")
            return
        if m:
            f["suggestion"] = m["answer"]
    ask("Required, and I'm not sure what to put")