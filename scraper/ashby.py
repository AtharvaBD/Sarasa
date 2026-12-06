"""Ashby job boards. One public JSON API per company token."""
import json
import urllib.request

from .text import html_to_text

API = "https://api.ashbyhq.com/posting-api/job-board/{token}"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(20_000_000).decode("utf-8", "replace"))


def list_postings(company, title_ok):
    for job in _get(API.format(token=company["token"])).get("jobs", []):
        if job.get("isListed") is False:
            continue
        title = job.get("title", "")
        if not title_ok(title):
            continue
        description = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml", ""))
        location = job.get("location", "")
        yield {
            "company": company["name"],
            "title": title,
            "link": job.get("jobUrl", ""),
            "location": location if isinstance(location, str) else "",
            "fetch": lambda d=description: d,
        }