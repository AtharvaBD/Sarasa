"""Turns the resumes you corrected (PDF) into training labels.

Put each corrected resume in corrected_resume/. The file name must start with the job id,
so keeping the generated name (42_Company_Title.pdf) works.

Run this any time to check your PDFs (train.py also runs it):
    python -m llm.trainers.resume_writer.pdf_labels
"""
import json
import re
import sys
import unicodedata

from llm.trainers.common import data
from llm.trainers.resume_writer.live import check
from poller import config
from resumegenerator import core

try:
    import pdfplumber
except ImportError:
    sys.exit("The PDF reader is missing. Run: pip install pdfplumber")

ROLE = "resume_writer"
FOLDER = config.ROOT / "corrected_resume"
NEEDED = 40

# section title in the PDF -> what it is. "other" sections are copied from your profile, so ignored.
SECTIONS = {
    "summary": "summary", "professional summary": "summary",
    "skills": "skills", "technical skills": "skills",
    "experience": "experience", "work experience": "experience", "research experience": "experience",
    "projects": "projects", "personal projects": "projects",
    "education": "other", "certifications": "other", "awards": "other",
}
GLYPHS = "•●▪■◦○‣∙"


def _is_bullet_char(ch):
    return ch in GLYPHS or "\ue000" <= ch <= "\uf8ff"    # Word's Symbol bullets land in this range


def read_lines(path):
    """The PDF's text lines, top to bottom: {text, x, top, bullet}."""
    lines, offset, pending = [], 0.0, False
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            # bullets drawn as small shapes (pdf.py does this when it can't find Arial)
            dots = [d for d in page.curves + page.rects if 2 < d["width"] < 8 and 2 < d["height"] < 8]
            for raw in page.extract_text_lines(x_tolerance=1.5):
                text = unicodedata.normalize("NFKC", raw["text"]).strip()
                bullet = bool(text) and _is_bullet_char(text[0])
                if bullet:
                    text = text[1:].strip()
                    if not text:            # the bullet came out as a line of its own
                        pending = True
                        continue
                else:
                    bullet = pending or any(
                        0 <= raw["x0"] - d["x1"] < 30 and d["top"] < raw["bottom"] and d["bottom"] > raw["top"]
                        for d in dots)
                pending = False
                if text:
                    lines.append({"text": text, "x": raw["x0"], "top": offset + raw["top"], "bullet": bullet})
            offset += float(page.height)
    if not lines:
        raise ValueError("no selectable text (is it a scan or an image?)")
    return lines


def _join(a, b):
    """Glue a wrapped line back on."""
    if not a:
        return b
    return a + b if re.search(r"\w-$", a) else f"{a} {b}"


def _skills(lines, margin):
    groups = []   # [category, items as text]
    for line in lines:
        text = line["text"]
        if ":" in text and (line["bullet"] or line["x"] <= margin + 8 or not groups):
            category, rest = text.split(":", 1)
            groups.append([category.strip(), rest.strip()])
        elif groups:
            groups[-1][1] = _join(groups[-1][1], text)
        else:
            raise ValueError(f"skills lines must look like 'Category: a, b, c', got '{text[:50]}'")
    # split on commas, but not the ones inside parentheses
    return [{"category": c, "items": [i.strip() for i in re.split(r",(?![^()]*\))", t) if i.strip()]}
            for c, t in groups]


def _entries(lines, section, profile, margin):
    """Experience or project lines -> the model's JSON shape."""
    key = "company" if section == "experience" else "name"
    known = profile.get(section, [])
    out, cur = [], None
    for line in lines:
        text = line["text"]
        if line["bullet"]:
            if cur is None:
                raise ValueError(f"a bullet comes before the first {section} heading: '{text[:50]}'")
            cur["bullets"].append(text)
            continue
        if cur and cur["bullets"] and line["x"] > margin + 8:      # the rest of a wrapped bullet
            cur["bullets"][-1] = _join(cur["bullets"][-1], text)
            continue
        found = core._match(text, known, key)
        if cur and not cur["bullets"] and (not found or found.get(key) == cur[key]):
            # the "title, dates" line under a heading; picks the right one if a company is listed twice
            for p in known:
                title = core._norm(p.get("title", ""))
                if p.get(key) == cur[key] and title and title in core._norm(text):
                    cur.update(title=p["title"], dates=p.get("dates", ""))
            continue
        cur = {key: found[key] if found else text}
        if section == "experience":
            cur.update(title=(found or {}).get("title", ""), dates=(found or {}).get("dates", ""))
        cur["bullets"] = []
        out.append(cur)
    return out


def parse_resume(path, profile):
    lines = read_lines(path)
    margin = min(line["x"] for line in lines)
    parts, current = {}, None
    for line in lines:
        name = SECTIONS.get(line["text"].lower().rstrip(":"))
        if name and not line["bullet"]:
            current = name
            parts.setdefault(name, [])
        elif current:                       # anything above the first title is your header
            parts[current].append(line)
    if not (parts.get("experience") or parts.get("projects")):
        raise ValueError("found no 'Experience' or 'Personal Projects' section title")
    summary = ""
    for line in parts.get("summary", []):
        summary = _join(summary, line["text"])
    return {"summary": summary,
            "skills": _skills(parts.get("skills", []), margin),
            "experience": _entries(parts.get("experience", []), "experience", profile, margin),
            "projects": _entries(parts.get("projects", []), "projects", profile, margin)}


def run():
    """Save a label for every new or changed PDF. Returns how many labels you have now."""
    FOLDER.mkdir(exist_ok=True)
    profile = core.load_profile()
    sp = data.spec(ROLE)
    examples = {e["id"]: e for e in data.logged_examples(sp)}
    old = {r["id"]: r for r in data.labels(ROLE)}

    resumes = {}
    for f in sorted(FOLDER.glob("*.pdf"), key=lambda p: p.stat().st_mtime):   # newest file wins
        found = re.match(r"\d+", f.name)
        if not found:
            print(f"REJECTED {f.name}: the file name must start with the job id")
            continue
        resumes[found[0]] = f

    for job_id, path in sorted(resumes.items(), key=lambda x: int(x[0])):
        example = examples.get(f"job-{job_id}")
        if not example:
            print(f"REJECTED {path.name}: job {job_id} is not in the call log, so there is no input to pair it with")
            continue
        guess = example["guess"] or {}   # suggestions aren't in your PDF, so they're kept from here
        try:
            answer = check({"resume": parse_resume(path, profile),
                            "suggestions": guess.get("suggestions", [])}, example["input"])
        except Exception as e:            # one bad PDF shouldn't stop the others
            why = str(e).replace(" (press e and remove it)", "").replace(" (left out of the PDF)", "")
            print(f"REJECTED {path.name}: {why}")
            continue
        before = old.get(example["id"])
        if not before or before["answer"] != answer or before["input"] != example["input"]:
            data.save_label(ROLE, example, answer)
        print(f"ok       {path.name}")
        chars = sum(len(m["content"]) for m in core.messages(example["input"])) + len(json.dumps(answer))
        if chars / 3.5 > sp["max_seq_length"]:
            print(f"         warning: about {int(chars / 3.5)} tokens, over max_seq_length "
                  f"({sp['max_seq_length']}); training will probably skip it")

    total = len(data.labels(ROLE))
    print(f"{total} of {NEEDED} corrected resumes ready")
    return total


if __name__ == "__main__":
    run()