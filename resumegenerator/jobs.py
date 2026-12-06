"""Reads jobs through poller.jobdb and decides which ones are worth a resume.

`python -m resumegenerator.jobs` prints every job as JSON (the website uses this).
"""
import json
import re

from poller import jobdb

PLATFORMS = {"handshake", "linkedin", "indeed", "glassdoor", "ziprecruiter"}


def safe_id(job_id):
    """Job id turned into a safe file name."""
    return re.sub(r"[^\w.-]", "_", str(job_id), flags=re.ASCII)


def _items(value):
    """A JSON-list column (or plain text) -> list of strings."""
    if not value:
        return []
    try:
        items = json.loads(value)
    except (TypeError, ValueError):
        items = [value]
    if not isinstance(items, list):
        items = [items]
    return [str(x).strip() for x in items if str(x).strip()]


def job_view(row):
    """One jobs row -> the fields the resume writer uses."""
    return {
        "id": row["id"],
        "company": (row["company"] or "").strip(),
        "title": (row["job_title"] or "").strip(),
        "job_type": row["job_type"] or "",
        "location": row["location"] or "",
        "description": (row["job_desc"] or "").strip(),
        "responsibilities": "\n".join(_items(row["responsibilities"])),
        "requirements": "\n".join(_items(row["requirements"])),
        "required_skills": _items(row["required_skills"]),
        "preferred_skills": _items(row["preferred_skills"]),
        "keywords": _items(row["keywords"]),
        "deadline": row["application_deadline"] or "",
        "link": row["link"] or "",
        "applied": bool(row["applied_at"]),
        "resume_path": row["resume_path"] or "",
        "rank": row["job_rank"],
    }


def load_jobs():
    jobdb.init_db()
    return [job_view(r) for r in jobdb.list_jobs()]


def check_job(job, min_chars=400):
    """(ok, reason). Same idea as the extractor's 'full job' rule: a real company and title,
    at least two of description / responsibilities / requirements-or-skills, and enough text."""
    if not job["company"] or not job["title"]:
        return False, "missing company or title"
    if job["company"].lower() in PLATFORMS:
        return False, "company is a job board name"
    skills = ", ".join(job["required_skills"] + job["preferred_skills"])
    filled = sum(bool(x) for x in (job["description"], job["responsibilities"],
                                   job["requirements"] or skills))
    size = len(job["description"]) + len(job["responsibilities"]) + len(job["requirements"]) + len(skills)
    if filled < 2:
        return False, "fewer than two of description, responsibilities, requirements"
    if size < min_chars:
        return False, f"only {size} characters of description (need {min_chars})"
    return True, "enough detail"


if __name__ == "__main__":
    out = []
    for job in load_jobs():
        ok, why = check_job(job)
        out.append({**job, "_eligible": ok, "_reason": why})
    print(json.dumps(out))