"""Greenhouse job boards. One public JSON API per company token."""
import json
import urllib.request

from .text import html_to_text

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(20_000_000).decode("utf-8", "replace"))


def _fetcher(token, job_id):
    def fetch():
        data = _get(f"{API.format(token=token)}/{job_id}")
        return html_to_text(data.get("content", ""), unescape_first=True)
    return fetch


def list_postings(company, title_ok):
    """Yields one dict per matching posting. The description is fetched later, only for new ones."""
    token = company["token"]
    for job in _get(API.format(token=token)).get("jobs", []):
        title = job.get("title", "")
        if not title_ok(title):
            continue
        yield {
            "company": company["name"],
            "title": title,
            "link": job.get("absolute_url", ""),
            "location": (job.get("location") or {}).get("name", ""),
            "fetch": _fetcher(token, job.get("id")),
        }