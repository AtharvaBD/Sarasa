"""Job extractor: reads an email, and if it isn't the real job description, follows the link
(via the link resolver) and reads the page instead. If that page is not the full description
either, it presses the page's best safe button (see linkresolver.click_through) or follows the
next best link.

Contract with the resolver (poller/linkresolver.py):
    rank_links(links, hint) -> the safe links, best first
    resolve(url, hint)      -> {"url", "title", "text", "links": ranked, "actions": [labels]} or None
    click_through(url, hint)-> same shape plus "clicked", or None

Usage (from sarasa/):
    python -m poller.extractor --selftest      # needs Ollama running
"""
import argparse
import json
import re

from poller import config, jobdb, llm_client, progress

try:
    from poller import linkresolver
except ImportError:   # Playwright missing
    linkresolver = None

E = config.cfg["extractor"]
MODEL = E["model"]
BODY_CHARS = E["body_chars"]
MAX_LINKS = E["max_links"]
ATTEMPTS = E["attempts"]
MAX_HOPS = E["max_resolver_hops"]
URL_CHARS = E["link_url_chars"]
TEXT_CHARS = E["link_text_chars"]
MAX_LIST = E["max_list_items"]
RESOLVE = E["resolve_links"]
EXTRACT_LABELS = set(E["extract_labels"])
PLATFORMS = {p.lower() for p in E["platform_names"]}
MIN_FULL_CHARS = E.get("min_full_chars", 250)   # real text a "full" description must contain

SYSTEM_PROMPT = llm_client.prompt("extractor")

TEXT_FIELDS = ("company", "job_title", "job_type", "job_desc", "department",
               "application_deadline", "company_size", "industry", "location",
               "recruiter_name", "recruiter_email")
LIST_FIELDS = ("responsibilities", "requirements", "keywords",
               "preferred_skills", "required_skills")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _job_schema():
    props = {"company": {"type": "string"}, "job_title": {"type": "string"},
             "is_full_jd": {"type": "boolean"}, "link_index": {"type": "integer"}}
    for f in TEXT_FIELDS:
        props.setdefault(f, {"type": "string"})
    for f in LIST_FIELDS:
        props[f] = {"type": "array", "items": {"type": "string"}}
    return {"type": "object", "properties": props, "required": list(props)}


SCHEMA = {"type": "object",
          "properties": {"jobs": {"type": "array", "items": _job_schema()}},
          "required": ["jobs"]}


# ---------- cleaning ----------

def _clean(raw):
    """Model output for one job -> tidy dict, or None if it's unusable."""
    job = {}
    for f in TEXT_FIELDS:
        v = raw.get(f)
        job[f] = v.strip() if isinstance(v, str) and v.strip() else None
    if job["company"] and job["company"].lower() in PLATFORMS:
        job["company"] = None            # a platform name is never the employer
    if not job["company"] or not job["job_title"]:
        return None
    if job["application_deadline"] and not DATE_RE.match(job["application_deadline"]):
        job["application_deadline"] = None
    if job["recruiter_email"] and not EMAIL_RE.match(job["recruiter_email"]):
        job["recruiter_email"] = None
    for f in LIST_FIELDS:
        v = raw.get(f)
        items = [str(x).strip() for x in v if str(x).strip()][:MAX_LIST] if isinstance(v, list) else []
        job[f] = items or None

    def size(v):
        return len(v) if isinstance(v, str) else sum(len(x) for x in v or [])
    substance = sum(bool(x) for x in (job["job_desc"], job["responsibilities"],
                                      job["requirements"] or job["required_skills"]))
    chars = sum(size(job[f]) for f in ("job_desc", "responsibilities", "requirements", "required_skills"))
    # The small model's flag alone is not trusted: a full JD also needs real text behind it.
    job["is_full_jd"] = (bool(raw.get("is_full_jd")) or substance >= 2) and chars >= MIN_FULL_CHARS
    idx = raw.get("link_index")
    job["link_index"] = idx if isinstance(idx, int) else -1
    return job


def _merge(base, new):
    """Page details win where the page actually has a value; otherwise keep the email's."""
    out = dict(base)
    for k, v in new.items():
        if k not in ("is_full_jd", "link_index") and v:
            out[k] = v
    out["is_full_jd"], out["link_index"] = new["is_full_jd"], new["link_index"]
    return out


def _words(s):
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def _best_match(jobs, title):
    if not jobs:
        return None
    want = _words(title)
    return max(jobs, key=lambda j: len(want & _words(j["job_title"])))


def _link(links, idx):
    return links[idx]["url"] if isinstance(idx, int) and 0 <= idx < len(links) else None


# ---------- talking to the model ----------

def _message(kind, meta, text, links, hint=""):
    link_lines = "\n".join(
        f"[{i}] {l['url'][:URL_CHARS]}" + (f"  (text: {l['text'][:TEXT_CHARS]})" if l.get("text") else "")
        for i, l in enumerate(links)) or "(none)"
    return (f"Source: {kind}\n{meta}\n" + (f"Job hint: {hint}\n" if hint else "")
            + f"\nText:\n{text[:BODY_CHARS]}\n\nLinks:\n{link_lines}")


def _ask(kind, meta, text, links, hint=""):
    """One model call -> list of cleaned jobs. ModelUnavailable propagates on purpose."""
    messages = [{"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _message(kind, meta, text, links, hint)}]
    for _ in range(ATTEMPTS):
        llm_client.raw_input = {"kind": kind, "meta": meta, "text": text, "links": links, "hint": hint}
        raw = llm_client.chat(MODEL, messages, SCHEMA)
        try:
            jobs = llm_client.parse_json(raw)["jobs"]
            if isinstance(jobs, list):
                cleaned = (_clean(j) for j in jobs if isinstance(j, dict))
                return [j for j in cleaned if j]
        except (ValueError, KeyError, TypeError):
            continue
    return []


# ---------- extraction ----------

def extract(email):
    """Returns a list of job dicts ready for jobdb.add_job (plus is_full_jd). May be empty."""
    links = email.get("urls") or []
    if linkresolver:                                  # drop footer/unsubscribe/social links, best first
        links = linkresolver.rank_links(links, email.get("subject", ""))
    links = links[:MAX_LINKS]
    meta = (f"From: {email.get('from_name', '')} <{email.get('from_addr', '')}>\n"
            f"Subject: {email.get('subject', '')}\nReceived: {email.get('received_at', '')}")
    found = _ask("email", meta, email.get("body_text") or "", links)
    if len(found) > 1:
        # A digest listing several jobs never holds each job's full description.
        for j in found:
            j["is_full_jd"] = False

    out, seen = [], set()
    for job in found:
        final_link = next_link = _link(links, job["link_index"])
        visited = {next_link} if next_link else set()
        page_url, can_click, hops = None, False, 0
        while not job["is_full_jd"] and RESOLVE and linkresolver and hops < MAX_HOPS:
            hint = f"{job['company']} {job['job_title']}"
            if next_link:
                progress.note(f"not a full JD, following link (hop {hops + 1}/{MAX_HOPS}): {next_link[:80]}")
                with progress.stage("resolve link"):
                    page = linkresolver.resolve(next_link, hint)
            elif can_click:
                progress.note(f"not a full JD, pressing the page's best button (hop {hops + 1}/{MAX_HOPS})")
                with progress.stage("press button"):
                    page = linkresolver.click_through(page_url, hint)
            else:
                break
            hops += 1
            if not page:
                break
            final_link = page["url"]
            visited.add(page["url"])
            job_links = page.get("links") or []       # already ranked by the resolver
            with progress.stage("extract page"):
                on_page = _ask("web page", f"URL: {page['url']}\nTitle: {page.get('title', '')}",
                               page.get("text", ""), job_links[:10], hint)
            match = _best_match(on_page, job["job_title"])
            if not match:
                break
            job = _merge(job, match)
            if job["is_full_jd"]:
                break
            # Not the full posting yet: press the page's best safe button once, else follow the best link.
            page_url = page["url"]
            can_click = bool(page.get("actions")) and not page.get("clicked")
            fresh = [l["url"] for l in job_links if l["url"] not in visited]
            next_link = None if can_click or not fresh else fresh[0]
            if next_link:
                visited.add(next_link)

        key = (job["company"].lower(), job["job_title"].lower())
        if key in seen:
            continue
        seen.add(key)
        job["link"] = final_link
        job["source_email_id"] = email.get("id")
        out.append(job)
    return out


def save(jobs, dry_run=False):
    """Print what was found and (unless dry_run) write it to the database."""
    if not jobs:
        print("   -> job-related, but no specific job found to save")
        return 0
    added = 0
    for j in jobs:
        kind = "full JD" if j["is_full_jd"] else "partial"
        print(f"   -> {j['company']} | {j['job_title']} | {kind} | {j['link'] or 'no link'}")
        if not dry_run:
            added += bool(jobdb.add_job(j))
    print(f"   saved {added} new of {len(jobs)}" if not dry_run else "   (dry run: not saved)")
    return added


# ---------- self-test (live model) ----------

SAMPLES = [
    {"id": "t1", "from_name": "Handshake", "from_addr": "no-reply@joinhandshake.com",
     "subject": "2 new jobs match your profile", "received_at": "2026-11-30T12:00:00+00:00",
     "body_text": "Data Analyst Co-op at Initech, Chicago IL. Apply by Dec 15.\n"
                  "Software Engineering Intern at Acme Robotics.",
     "urls": [{"url": "https://app.joinhandshake.com/jobs/111", "text": "Data Analyst Co-op"},
              {"url": "https://app.joinhandshake.com/jobs/222", "text": "Software Engineering Intern"}]},
    {"id": "t2", "from_name": "Dr. Patel", "from_addr": "patel@illinois.edu",
     "subject": "Undergraduate research assistant opening", "received_at": "2026-11-30T12:00:00+00:00",
     "body_text": "My lab in Computer Science is hiring an undergraduate RA for spring 2027. You will "
                  "clean datasets and run experiments in Python. Requirements: CS 225, comfort with "
                  "Python. Send your CV to patel@illinois.edu by 2026-12-20.",
     "urls": []},
]


def selftest():
    print(f"model={MODEL}  resolver={'yes' if linkresolver else 'not available'}")
    for em in SAMPLES:
        print(f"\n{em['subject']}")
        jobs = extract(em)
        for j in jobs:
            print(json.dumps({k: v for k, v in j.items() if v not in (None, [], -1)}, indent=2))
        print(f"{len(jobs)} job(s)")


if __name__ == "__main__":
    argparse.ArgumentParser().add_argument("--selftest", action="store_true")
    selftest()