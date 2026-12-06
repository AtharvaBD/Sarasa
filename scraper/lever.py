"""Lever job boards. One public JSON API per company token."""
import json
import urllib.request

from .text import html_to_text

API = "https://api.lever.co/v0/postings/{token}?mode=json"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(20_000_000).decode("utf-8", "replace"))


def _description(job):
    parts = [job.get("descriptionPlain") or html_to_text(job.get("description", ""))]
    for section in job.get("lists") or []:
        parts.append(section.get("text", ""))
        parts.append(html_to_text(section.get("content", "")))
    parts.append(job.get("additionalPlain") or html_to_text(job.get("additional", "")))
    return "\n".join(p for p in parts if p)


def list_postings(company, title_ok):
    jobs = _get(API.format(token=company["token"]))
    if not isinstance(jobs, list):
        return
    for job in jobs:
        title = job.get("text", "")
        if not title_ok(title):
            continue
        yield {
            "company": company["name"],
            "title": title,
            "link": job.get("hostedUrl", ""),
            "location": (job.get("categories") or {}).get("location", "") or "",
            "fetch": lambda j=job: _description(j),
        }