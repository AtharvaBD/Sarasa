"""Shared cover-letter pieces: call the model, check the answer, save files.
Used by generator.py and by the trainer files in llm/trainers/cover_letter_writer/."""
import json
import re
from datetime import date, datetime, timezone

from poller import config, jobdb, llm_client
from resumegenerator import core as resume
from resumegenerator.jobs import safe_id

ROLE = "cover_letter_writer"
PROMPT_FILE = config.ROOT / "coverlettergenerator" / "prompts" / "cover_letter_writer.txt"
OUT = resume.CALL_LOG.parent / "cover_letters"      # data/cover_letters/<id>.json
OUT_PDF = config.ROOT / "output_cover_letter"       # <id>_<company>_<title>.pdf
MIN_WORDS, MAX_WORDS = 180, 380
# A sentence with less than this share of words from your profile or the job gets a warning.
MIN_OVERLAP = 0.25

_S = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "paragraphs": {"type": "array", "items": _S},
        "suggestions": {"type": "array", "items": {
            "type": "object", "properties": {"type": _S, "text": _S}, "required": ["type", "text"]}},
    },
    "required": ["paragraphs", "suggestions"],
}


def settings():
    s = {**resume.DEFAULTS, **config.cfg.get(ROLE, {})}
    if "model" not in s:
        raise SystemExit(f'Add a "{ROLE}" section with a "model" entry to poller/config.json.')
    return s


def messages(inp):
    """The chat the model sees, shared by generating, labeling and training."""
    system = PROMPT_FILE.read_text(encoding="utf-8").strip()
    return [{"role": "system", "content": system + "\n/no_think"},
            {"role": "user", "content": inp}]


def normalize(data):
    """A model answer (dict) -> {"paragraphs", "suggestions"}; raises ValueError if unusable."""
    if not isinstance(data, dict) or not isinstance(data.get("paragraphs"), list):
        raise ValueError("answer has no 'paragraphs' list")
    paragraphs = [" ".join(str(p).split()) for p in data["paragraphs"]]
    # the greeting and sign-off are added by code, so drop any the model wrote
    paragraphs = [p for p in paragraphs
                  if p and not re.match(r"(dear\b|sincerely|best regards|kind regards)", p, re.I)]
    if not paragraphs:
        raise ValueError("the letter is empty")
    suggestions = [{"type": str(x.get("type") or "other"), "text": str(x["text"])}
                   for x in data.get("suggestions") or [] if isinstance(x, dict) and x.get("text")]
    return {"paragraphs": paragraphs, "suggestions": suggestions}


def _has(term, text):
    return re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9+#])", text) is not None


def _numbers(text):
    return re.findall(r"\d+(?:\.\d+)?", text.replace(",", ""))


def guard(profile, out, job_text):
    """Warnings for claims that may not be true. `job_text` is the JOB part of the model input.
    This is a word-level check: still read every letter before sending it."""
    letter = " ".join(out["paragraphs"])
    low, mine, job = letter.lower(), json.dumps(profile).lower(), job_text.lower()
    problems = []
    known = set(_numbers(mine)) | set(_numbers(job))
    for n in dict.fromkeys(_numbers(letter)):
        if n not in known:
            problems.append(f"number: '{n}' is not in your profile or the job")
    skills = []
    for line in job_text.splitlines():
        if line.startswith(("Required skills:", "Preferred skills:", "Keywords:")):
            skills += [x.strip() for x in line.split(":", 1)[1].split(",") if x.strip()]
    for skill in dict.fromkeys(skills):
        if _has(skill, low) and not _has(skill, mine):
            problems.append(f"skill: '{skill}' is in the job but not your profile")
    base = resume._roots(mine + " " + job)
    for sentence in re.split(r"(?<=[.!?])\s+", letter):
        words = resume._roots(sentence)
        if len(words) >= 6 and len(words & base) / len(words) < MIN_OVERLAP:
            problems.append(f"unsupported?: '{sentence[:70]}...'")
    if re.search(r"\[[^\]]*\]|\{[^}]*\}|<[^>]*>", letter):
        problems.append("placeholder: the letter still has a bracketed blank")
    count = len(letter.split())
    if not MIN_WORDS <= count <= MAX_WORDS:
        problems.append(f"length: {count} words (aim for {MIN_WORDS}-{MAX_WORDS})")
    return problems


def assemble(profile, job, out):
    today = date.today()
    return {"name": profile.get("name", ""),
            "contact": " | ".join(str(v) for v in profile.get("contact", {}).values() if v),
            "date": f"{today:%B} {today.day}, {today.year}",
            "greeting": f"Dear {job['company']} Hiring Team,",
            "paragraphs": out["paragraphs"]}


def render_text(full):
    return "\n\n".join([full["date"], full["greeting"], *full["paragraphs"],
                        f"Sincerely,\n{full['name']}"])


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log_call(job, s, inp, reply):
    row = {"time": _now(), "role": ROLE, "email_id": f"job-{job['id']}", "model": s["model"],
           "input": inp, "output": reply}
    resume.CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
    with resume.CALL_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def existing(job):
    return list(OUT_PDF.glob(f"{safe_id(job['id'])}_*.pdf"))


def write_outputs(job, profile, s, out):
    try:
        from . import pdf
    except ImportError:
        raise SystemExit("The PDF library is missing. Run: pip install reportlab")
    OUT.mkdir(parents=True, exist_ok=True)
    full = assemble(profile, job, out)
    stem = f"{safe_id(job['id'])}_{resume._slug(job['company'])}_{resume._slug(job['title'])}"
    for old in existing(job):
        old.unlink()
    pdf.build_letter_pdf(OUT_PDF / f"{stem}.pdf", full)
    out["files"] = {"pdf": f"output_cover_letter/{stem}.pdf"}
    payload = {"job": {"id": job["id"], "company": job["company"], "title": job["title"]},
               "model": s["model"], "generated_at": _now(), **out, "text": render_text(full)}
    (OUT / f"{safe_id(job['id'])}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    jobdb.set_cover_letter(job["id"], out["files"]["pdf"])


def generate(job, profile, s, save=True):
    inp = resume.build_input(job, profile, s)
    reply = llm_client.chat(s["model"], messages(inp), SCHEMA)
    if save:
        log_call(job, s, inp, reply)
    out = normalize(llm_client.parse_json(reply))
    out["problems"] = guard(profile, out, inp.split(resume.MARK)[0])
    if save:
        write_outputs(job, profile, s, out)
    return out