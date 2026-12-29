"""Shared resume-writer pieces: build the model input, call the model, check the answer, save files.
Used by generator.py and by the trainer files in llm/trainers/resume_writer/."""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from poller import config, jobdb, llm_client
from .jobs import safe_id

ROLE = "resume_writer"
PROMPT_FILE = config.ROOT / "resumegenerator" / "prompts" / "resume_writer.txt"
PROFILE_FILE = config.ROOT / "systemdata" / "profile.json"
CALL_LOG = Path(config.path("call_log"))
OUT = CALL_LOG.parent / "resumes"            # data/resumes/<id>.json and .md (the website reads these)
OUT_PDF = config.ROOT / "output_resume"      # the finished PDFs: <id>_<company>_<title>.pdf
MARK = "PROFILE (JSON)\n"
DEFAULTS = {"min_chars": 400, "max_job_chars": 6000}
# Share of a bullet's words that must come from its profile entry. Low, so a bullet can be reworded for
# another field but an unrelated one is still caught. Lower it to allow more; 0 turns the check off.
MIN_OVERLAP = 0.2

_S = {"type": "string"}
_LIST = {"type": "array", "items": _S}


def _obj(**props):
    return {"type": "object", "properties": props, "required": list(props)}


def _many(**props):
    return {"type": "array", "items": _obj(**props)}


# What the model writes. Education, certifications, awards and contact details are not here:
# they are copied from your profile by assemble().
SCHEMA = _obj(
    resume=_obj(summary=_S,
                skills=_many(category=_S, items=_LIST),
                experience=_many(company=_S, title=_S, dates=_S, bullets=_LIST),
                projects=_many(name=_S, bullets=_LIST)),
    suggestions=_many(type=_S, text=_S))


def settings():
    s = {**DEFAULTS, **config.cfg.get(ROLE, {})}
    if "model" not in s:
        raise SystemExit('Add a "resume_writer" section with a "model" entry to poller/config.json.')
    return s


def system_prompt():
    return PROMPT_FILE.read_text(encoding="utf-8").strip()


def load_profile():
    if not PROFILE_FILE.exists():
        raise FileNotFoundError(f"Missing {PROFILE_FILE}. Create it from your resume (see the README).")
    return json.loads(PROFILE_FILE.read_text(encoding="utf-8"))


def messages(inp):
    """The chat the model sees. Used for generating, labeling, training and testing, so they all match.
    /no_think is Qwen3's switch for skipping its long reasoning step."""
    # inputs logged before cover letters were removed still carry this line
    inp = re.sub(r"\nCOVER LETTER REQUESTED: (?:yes|no)", "", inp)
    return [{"role": "system", "content": system_prompt() + "\n/no_think"},
            {"role": "user", "content": inp}]


def model_profile(profile):
    """Only the parts the model tailors (plus your interests, used for the summary). Keeps the input short."""
    return {k: profile[k] for k in ("interests", "skills", "experience", "projects") if k in profile}


def build_input(job, profile, s):
    cap = s["max_job_chars"]
    parts = [f"Company: {job['company']}", f"Title: {job['title']}"]
    for label, key in (("Type", "job_type"), ("Location", "location")):
        if job[key]:
            parts.append(f"{label}: {job[key]}")
    for label, key in (("Description", "description"), ("Responsibilities", "responsibilities"),
                       ("Requirements", "requirements")):
        if job[key]:
            parts.append(f"{label}: {job[key][:cap]}")
    for label, key in (("Required skills", "required_skills"), ("Preferred skills", "preferred_skills"),
                       ("Keywords", "keywords")):
        if job[key]:
            parts.append(f"{label}: " + ", ".join(job[key]))
    return ("JOB\n" + "\n".join(parts) + "\n\n"
            + MARK + json.dumps(model_profile(profile), ensure_ascii=False))


def _refile(resume):
    """A profile project listed under Experience is moved to projects, so it isn't thrown out."""
    try:
        profile = load_profile()
    except (OSError, ValueError):
        return resume
    jobs, moved = [], []
    for item in resume.get("experience") or []:
        if isinstance(item, dict) and not _match(item.get("company", ""), profile.get("experience", []), "company"):
            project = _match(item.get("company", ""), profile.get("projects", []), "name")
            if project:
                moved.append({"name": project["name"], "bullets": item.get("bullets") or []})
                continue
        jobs.append(item)
    if not moved:
        return resume
    return {**resume, "experience": jobs, "projects": list(resume.get("projects") or []) + moved}


def normalize(data):
    """A model answer (dict) -> {"resume", "suggestions"}; raises ValueError if unusable."""
    if not isinstance(data, dict) or not isinstance(data.get("resume"), dict):
        raise ValueError("answer has no 'resume' section")
    suggestions = [{"type": str(x.get("type") or "other"), "text": str(x["text"])}
                   for x in data.get("suggestions") or [] if isinstance(x, dict) and x.get("text")]
    return {"resume": _refile(data["resume"]), "suggestions": suggestions}


def _norm(x):
    return re.sub(r"[^a-z0-9]", "", str(x).lower())


def _match(name, entries, key):
    """The profile entry a heading from the model refers to (exact, or one contains the other)."""
    n = _norm(name)
    for e in entries:
        k = _norm(e.get(key, ""))
        if n and k and (n == k or (min(len(n), len(k)) >= 8 and (n in k or k in n))):
            return e
    return None


def _skills(resume):
    return [(str(s.get("category", "")), [str(i) for i in s.get("items") or []])
            for s in resume.get("skills") or [] if isinstance(s, dict)]


def _bullets(item):
    return [str(b) for b in item.get("bullets") or []]


_STOP = {"with", "that", "using", "through", "from", "into", "across", "their", "this", "which", "while",
         "between", "over", "such", "also", "been", "have", "will", "your", "than", "them", "they", "were",
         "the", "and", "for", "are", "was", "per", "its", "all"}


def _roots(text):
    """Word stems (first 5 letters), so analyzed / analysis / analytics count as the same word."""
    return {w[:5] for w in re.findall(r"[a-z0-9]{3,}", str(text).lower()) if w not in _STOP}


def job_terms(job):
    """Stems of everything the job posting says. Used to rank entries, bullets and skills."""
    return _roots(" ".join([job["title"], job["description"], job["responsibilities"], job["requirements"],
                            *job["required_skills"], *job["preferred_skills"], *job["keywords"]]))


def _score(text, terms):
    """How much of `text` matches the job. Divided by sqrt(length) so long entries don't win by size."""
    r = _roots(text)
    return len(r & terms) / (len(r) ** 0.5 or 1)


def _share(bullet, existing):
    """The largest share of the bullet's words found in any one bullet of `existing`."""
    w = _roots(bullet)
    return max((len(w & _roots(e)) / max(1, len(w)) for e in existing), default=0.0)


def _dup(bullet, existing):
    """True if the bullet mostly repeats one already in `existing` (e.g. a reworded copy of it)."""
    return _share(bullet, existing) >= 0.7


_PAST = {"led", "built", "ran", "wrote", "drove", "made", "won", "took", "taught", "cut"}


def _past_tense(bullet):
    m = re.match(r"[A-Za-z]+", bullet.strip())
    w = m.group(0).lower() if m else ""
    return w in _PAST or (w.endswith("ed") and len(w) > 3)


def _tense_flip(bullet, entry):
    """True if the model turned an ongoing profile bullet ('Leading ...') into past tense ('Led ...').
    Only fires on 'Present' roles whose own profile bullets are not past tense, so honest
    past-tense accomplishments inside an ongoing role (like 'Formulated ...') are left alone."""
    ongoing = "present" in str(entry.get("dates", "")).lower()
    return ongoing and _past_tense(bullet) and not any(_past_tense(b) for b in _bullets(entry))


def _supported(bullet, entry):
    """True if enough of the bullet's words come from the profile entry it belongs to (MIN_OVERLAP).
    This only catches bullets that have little to do with the entry; it can't check the facts."""
    base = _roots(" ".join([entry.get("company", ""), entry.get("name", ""), entry.get("title", "")]
                           + _bullets(entry)))
    mine = _roots(bullet)
    return not mine or len(mine & base) / len(mine) >= MIN_OVERLAP


def guard(profile, out):
    """Warnings for anything in the resume that is not in the profile: invented employers or projects,
    bullets that say something new, skills, and numbers. Empty list means clean."""
    resume = out.get("resume") if isinstance(out, dict) else None
    if not isinstance(resume, dict):
        return ["no resume section"]
    problems = []
    texts = [str(resume.get("summary") or "")]
    for section, key in (("experience", "company"), ("projects", "name")):
        for item in resume.get(section) or []:
            if not isinstance(item, dict):
                continue
            found = _match(item.get(key, ""), profile.get(section, []), key)
            if not found:
                problems.append(f"{section}: '{item.get(key)}' is not in your profile (left out of the PDF)")
                continue
            for b in _bullets(item):
                texts.append(b)
                if not _supported(b, found):
                    problems.append(f"bullet: '{b[:60]}...' says something your profile does not (left out of the PDF)")
                if _tense_flip(b, found):
                    problems.append(f"tense: '{b[:40]}...' is past tense but the role is ongoing")
    haystack = _norm(json.dumps(profile))
    for _, items in _skills(resume):
        for skill in items:
            texts.append(skill)
            if _norm(skill) not in haystack:
                problems.append(f"skills: '{skill}' is not in your profile (left out of the PDF)")
    known = set(re.findall(r"\d+(?:\.\d+)?", json.dumps(profile)))
    for n in dict.fromkeys(re.findall(r"\d+(?:\.\d+)?", " ".join(texts))):
        if n not in known:
            problems.append(f"number: '{n}' is not in your profile")
    return problems


def assemble(profile, out, job=None):
    """The finished resume: the model's tailored parts plus your header, education, certifications
    and awards. Entry headings, roles and dates always come from your profile. Anything the model made
    up (unknown entries, new bullets, skills not in your profile) is left out. With `job`, entries,
    bullets and skills are ordered by how well they match the posting, and skill categories that match
    nothing in it are dropped (as long as at least two categories remain)."""
    r = out["resume"]
    haystack = _norm(json.dumps(profile))
    terms = job_terms(job) if job else set()

    def entries(section, key):
        result = []
        for item in r.get(section) or []:
            found = _match(item.get(key, ""), profile.get(section, []), key) if isinstance(item, dict) else None
            if not found:
                continue
            good = [b for b in _bullets(item) if _supported(b, found) and not _tense_flip(b, found)] \
                   or _bullets(found)
            good.sort(key=lambda b: -_score(b, terms))
            result.append({**found, "bullets": good})
        result.sort(key=lambda e: -_score(" ".join([e.get(key, ""), e.get("title", "")] + e["bullets"]), terms))
        return result

    skills = []
    for category, items in _skills(r):
        items = [i for i in items if _norm(i) in haystack]
        items.sort(key=lambda i: -bool(_roots(i) & terms))
        if items:
            skills.append({"category": category, "items": items})
    if terms:
        keep = [g for g in skills if any(_roots(i) & terms for i in g["items"])]
        skills = keep if len(keep) >= 2 else skills
        skills.sort(key=lambda g: -sum(bool(_roots(i) & terms) for i in g["items"]))

    return {"name": profile.get("name", ""),
            "contact": " | ".join(str(v) for v in profile.get("contact", {}).values() if v),
            "summary": str(r.get("summary") or ""),
            "skills": skills,
            "education": profile.get("education", []),
            "experience": entries("experience", "company"),
            "projects": entries("projects", "name"),
            "certifications": profile.get("certifications", []),
            "awards": profile.get("awards", [])}


def fill_page(full, profile, fits):
    """Use the empty space on the page: add the profile entries the model left out (at the end), then
    profile bullets it left out, for as long as the resume still fits on one page. Bullets that just
    repeat a reworded one already there are skipped. Skills are never added back: the tailored
    skills section stays as it is. `fits` comes from pdf.py."""
    keys = (("experience", "company"), ("projects", "name"))
    for section, key in keys:
        for src in profile.get(section, []):
            if _match(src.get(key, ""), full[section], key):
                continue
            trial = {**full, section: full[section] + [{**src, "bullets": _bullets(src)}]}
            if fits(trial):
                full = trial
    for section, key in keys:
        for i, entry in enumerate(full[section]):
            src = _match(entry.get(key, ""), profile.get(section, []), key) or {}
            have = full[section][i]["bullets"]
            # only as many as are missing, so a reworded bullet doesn't get its original added next to it
            missing = max(0, len(_bullets(src)) - len(have))
            left = sorted((b for b in _bullets(src) if not _dup(b, have)), key=lambda b: _share(b, have))
            for b in left[:missing]:
                new = [dict(e) for e in full[section]]
                new[i]["bullets"] = new[i]["bullets"] + [b]
                trial = {**full, section: new}
                if fits(trial):
                    full = trial
    return full


def render_markdown(full):
    L = [f"# {full['name']}", full["contact"], ""]
    if full["summary"]:
        L += [full["summary"], ""]
    if full["skills"]:
        L += ["## Skills"] + [f"- **{s['category']}:** {', '.join(s['items'])}" for s in full["skills"]] + [""]
    if full["education"]:
        L.append("## Education")
        for ed in full["education"]:
            L += [f"**{ed.get('school', '')}**"] + ed.get("lines", []) + [""]
    for title, key, head in (("Experience", "experience", "company"), ("Personal Projects", "projects", "name")):
        if full[key]:
            L.append(f"## {title}")
            for i in full[key]:
                role = ", ".join(x for x in (i.get("title"), i.get("dates")) if x)
                L += [f"**{i.get(head, '')}**"] + ([f"*{role}*"] if role else []) + [f"- {b}" for b in i["bullets"]] + [""]
    for title, key in (("Certifications", "certifications"), ("Awards", "awards")):
        if full[key]:
            L += [f"## {title}"] + [f"- {x}" for x in full[key]] + [""]
    return "\n".join(L)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _slug(text):
    return re.sub(r"[^A-Za-z0-9]+", "_", str(text)).strip("_")[:40]


def log_call(job, s, inp, reply):
    """Same format as the poller's call log, so the labeling tool picks it up."""
    row = {"time": _now(), "role": ROLE, "email_id": f"job-{job['id']}", "model": s["model"],
           "input": inp, "output": reply}
    CALL_LOG.parent.mkdir(parents=True, exist_ok=True)
    with CALL_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_outputs(job, profile, s, out):
    try:
        from . import pdf
    except ImportError:
        raise SystemExit("The PDF library is missing. Run: pip install reportlab")
    OUT.mkdir(parents=True, exist_ok=True)
    full = fill_page(assemble(profile, out, job), profile, pdf.fits)
    stem = f"{safe_id(job['id'])}_{_slug(job['company'])}_{_slug(job['title'])}"
    for old in OUT_PDF.glob(f"{safe_id(job['id'])}_*.pdf"):    # a rerun replaces the old files
        old.unlink()
    pdf.build_resume_pdf(OUT_PDF / f"{stem}.pdf", full)
    out["files"] = {"pdf": f"output_resume/{stem}.pdf"}
    markdown = render_markdown(full)
    payload = {"job": {"id": job["id"], "company": job["company"], "title": job["title"]},
               "model": s["model"], "generated_at": _now(), **out, "markdown": markdown}
    name = safe_id(job["id"])
    (OUT / f"{name}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / f"{name}.md").write_text(markdown, encoding="utf-8")
    jobdb.set_resume(job["id"], out["files"]["pdf"], None)


def generate(job, profile, s, save=True):
    inp = build_input(job, profile, s)
    reply = llm_client.chat(s["model"], messages(inp), SCHEMA)
    if save:
        log_call(job, s, inp, reply)
    out = normalize(llm_client.parse_json(reply))
    out["problems"] = guard(profile, out)
    if save:
        write_outputs(job, profile, s, out)
    return out