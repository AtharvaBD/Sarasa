"""Workday career sites. Each site has a public JSON endpoint.

companies.json needs: host (lilly.wd5.myworkdayjobs.com), tenant (lilly) and site (the first
path segment of any job link on that site).
"""
import json
import urllib.request

from .text import html_to_text

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HEADERS = {"User-Agent": UA, "Accept": "application/json", "Accept-Language": "en-US,en;q=0.9"}


def _request(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = dict(HEADERS)
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read(10_000_000).decode("utf-8", "replace"))


def _fetcher(base, path):
    def fetch():
        info = _request(base + path).get("jobPostingInfo", {})
        head = [f"Location: {info['location']}" if info.get("location") else "",
                f"Posted: {info['startDate']}" if info.get("startDate") else ""]
        return "\n".join(h for h in head if h) + "\n" + html_to_text(info.get("jobDescription", ""))
    return fetch


def list_postings(company, title_ok, max_pages=10):
    host, tenant, site = company["host"], company["tenant"], company["site"]
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    seen = set()
    for term in company.get("searches", ["intern", "co-op"]):
        offset, total = 0, None
        for _ in range(max_pages):
            data = _request(base + "/jobs", {"appliedFacets": {}, "limit": 20,
                                            "offset": offset, "searchText": term})
            posts = data.get("jobPostings") or []
            if total is None:
                total = data.get("total", 0)
            if not posts:
                break
            for p in posts:
                path = p.get("externalPath", "")
                title = p.get("title", "")
                if not path or path in seen or not title_ok(title):
                    continue
                seen.add(path)
                yield {
                    "company": company["name"],
                    "title": title,
                    "link": f"https://{host}/{site}{path}",
                    "location": p.get("locationsText", ""),
                    "fetch": _fetcher(base, path),
                }
            offset += len(posts)
            if offset >= (total or 0):
                break