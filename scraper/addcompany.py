"""Adds companies to companies.json, by hand or from an online list (GitHub README or listings.json).

  python -m scraper.addcompany https://boards.greenhouse.io/stripe        # name guessed from the URL
  python -m scraper.addcompany "Stripe" https://stripe.com/jobs           # any careers/home URL
  python -m scraper.addcompany --github OWNER/REPO --dry-run              # import from a GitHub list repo
  python -m scraper.addcompany --github https://raw.githubusercontent.com/.../README.md
  python -m scraper.addcompany --github OWNER/REPO --include-browser      # also add sites without a job-board API
  python -m scraper.addcompany --list
  python -m scraper.addcompany --remove "Stripe"
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlparse

from . import settings, workday

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
URL_RE = re.compile(r"https?://[^\s)\]\"'<>]+")
SKIP_HOSTS = ("github.com", "githubusercontent.com", "simplify.jobs", "shields.io", "imgur.com", "discord.gg",
              "discord.com", "linkedin.com", "indeed.com", "glassdoor.com", "twitter.com", "x.com",
              "notion.so", "google.com", "forms.gle", "youtube.com", "facebook.com", "instagram.com")


# ---------------------------------------------------------------- recognizing job boards

def detect(url):
    u = urlparse(url.strip())
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    if not host:
        return None
    if host.endswith("greenhouse.io"):
        if parts[:1] == ["embed"]:
            token = parse_qs(u.query).get("for", [""])[0]
        else:
            token = parts[0] if parts else ""
        return {"source": "greenhouse", "token": token} if token else None
    if host == "jobs.lever.co" and parts:
        return {"source": "lever", "token": parts[0]}
    if host == "jobs.ashbyhq.com" and parts:
        return {"source": "ashby", "token": parts[0]}
    if host.endswith(".myworkdayjobs.com"):
        segs = [p for p in parts if not re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", p)]
        if segs:
            return {"source": "workday", "host": host, "tenant": host.split(".")[0], "site": segs[0]}
    return None


def ident(spec):
    try:
        s = spec["source"]
        if s in ("greenhouse", "lever", "ashby"):
            return (s, spec["token"].lower())
        if s == "workday":
            return (s, spec["host"].lower(), spec["site"].lower())
        host = (urlparse(spec["start"]).hostname or "").lower()
        return ("browser", host[4:] if host.startswith("www.") else host)
    except KeyError:
        return None


def guess_name(spec, url):
    raw = spec.get("token") or spec.get("tenant") or ""
    if not raw:
        host = (urlparse(url).hostname or "").lower()
        labels = [x for x in host.split(".") if x not in ("www", "careers", "jobs", "com", "org", "net", "co", "io", "edu")]
        raw = labels[-1] if labels else host
    return re.sub(r"[-_]+", " ", raw).title()


def clean_name(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_`]", "", s)
    s = re.sub(r"^[^A-Za-z0-9]+", "", s)
    return re.sub(r"\s+", " ", s).strip()[:60]


def _open(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=20) as r:
        return r.read(3_000_000).decode("utf-8", "replace")


def works(spec):
    """True if the company's job-board API answers. Browser entries are not checked."""
    s = spec["source"]
    try:
        if s == "greenhouse":
            _open(f"https://boards-api.greenhouse.io/v1/boards/{spec['token']}/jobs")
        elif s == "lever":
            if not isinstance(json.loads(_open(f"https://api.lever.co/v0/postings/{spec['token']}?mode=json&limit=1")), list):
                return False
        elif s == "ashby":
            _open(f"https://api.ashbyhq.com/posting-api/job-board/{spec['token']}")
        elif s == "workday":
            base = f"https://{spec['host']}/wday/cxs/{spec['tenant']}/{spec['site']}"
            _open(base + "/jobs", {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": "intern"})
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- reading online lists

def _fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(30_000_000).decode("utf-8", "replace")


def fetch_list(arg):
    if arg.startswith("http"):
        return _fetch(arg), arg
    candidates = [f"https://raw.githubusercontent.com/{arg}/{b}/.github/scripts/listings.json" for b in ("dev", "main", "master")]
    candidates += [f"https://raw.githubusercontent.com/{arg}/{b}/README.md" for b in ("dev", "main", "master")]
    for url in candidates:
        try:
            return _fetch(url), url
        except Exception:
            continue
    sys.exit(f"Could not read a list from '{arg}'. Pass a raw README/JSON URL instead.")


def parse_entries(text):
    """Returns [(company name or '', [urls])]."""
    try:
        data = json.loads(text)
    except Exception:
        data = None
    if isinstance(data, list):
        out = []
        for d in data:
            if not isinstance(d, dict) or d.get("active") is False or d.get("is_visible") is False:
                continue
            url = d.get("url") or d.get("link") or ""
            if url:
                out.append((clean_name(d.get("company_name") or d.get("company") or ""), [url]))
        return out

    out, last = [], ""

    def add(name, urls):
        nonlocal last
        name = clean_name(name)
        if name:
            last = name
        else:
            name = last
        urls = [html.unescape(u).rstrip(".,;") for u in urls]
        if urls:
            out.append((name, urls))

    if re.search(r"<tr", text, re.I):
        for row in re.split(r"(?i)<tr[^>]*>", text)[1:]:
            tds = re.findall(r"(?is)<td[^>]*>(.*?)</td>", row)
            add(tds[0] if tds else "", URL_RE.findall(row))
    for line in text.splitlines():
        if line.lstrip().startswith("|") and "http" in line:
            add(line.strip().strip("|").split("|")[0], URL_RE.findall(line))
    return out


def entries_to_specs(entries, include_browser):
    specs = {}
    for name, urls in entries:
        spec, src = None, ""
        for u in urls:
            spec = detect(u)
            if spec:
                src = u
                break
        if not spec and include_browser:
            for u in urls:
                host = (urlparse(u).hostname or "").lower()
                if host and not any(host == h or host.endswith("." + h) for h in SKIP_HOSTS):
                    p = urlparse(u)
                    spec, src = {"source": "browser", "start": f"{p.scheme}://{p.netloc}"}, u
                    break
        if not spec:
            continue
        specs.setdefault(ident(spec), {"name": name or guess_name(spec, src), **spec})
    return list(specs.values())


# ---------------------------------------------------------------- companies.json

def save(cfg):
    tmp = settings.PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, settings.PATH)


def add_manual(cfg, items, dry):
    if len(items) == 1 and items[0].startswith("http"):
        name, url = "", items[0]
    elif len(items) == 2:
        name, url = items
    else:
        sys.exit('Usage: addcompany [NAME] URL   (for example: addcompany "Stripe" https://stripe.com/jobs)')
    spec = detect(url)
    if spec and not works(spec):
        print(f"  {spec['source']} board for '{spec.get('token') or spec.get('site')}' did not answer; "
              "adding it as a browser company instead")
        spec = None
    if not spec:
        spec = {"source": "browser", "start": url}
    name = name or guess_name(spec, url)
    ids = {ident(c) for c in cfg["companies"]}
    names = {c["name"].casefold() for c in cfg["companies"]}
    if ident(spec) in ids or name.casefold() in names:
        sys.exit(f"{name} is already in companies.json")
    entry = {"name": name, **spec}
    print(f"add: {entry}")
    if not dry:
        cfg["companies"].append(entry)
        save(cfg)
        print("saved")


def add_from_list(cfg, arg, include_browser, limit, dry):
    text, src = fetch_list(arg)
    entries = parse_entries(text)
    specs = entries_to_specs(entries, include_browser)
    ids = {ident(c) for c in cfg["companies"]}
    names = {c["name"].casefold() for c in cfg["companies"]}
    fresh = [s for s in specs if ident(s) not in ids and s["name"].casefold() not in names]
    if limit:
        fresh = fresh[:limit]
    print(f"read {src}\n{len(entries)} rows, {len(specs)} companies recognised, {len(fresh)} not in companies.json yet")
    if not fresh:
        return
    with ThreadPoolExecutor(8) as ex:
        ok = list(ex.map(lambda s: s["source"] == "browser" or works(s), fresh))
    good = [s for s, k in zip(fresh, ok) if k]
    for s, k in zip(fresh, ok):
        detail = s.get("token") or s.get("site") or s.get("start")
        print(f"  {'+' if k else '-'} {s['name']} ({s['source']}: {detail}){'' if k else '  API did not answer, skipped'}")
    print(f"{len(good)} companies to add")
    if good and not dry:
        cfg["companies"].extend(good)
        save(cfg)
        print("saved. Preview with: python -m scraper.run --dry-run")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("items", nargs="*", help="[NAME] URL to add one company")
    ap.add_argument("--github", help="OWNER/REPO or a raw README/JSON URL with a list of internships")
    ap.add_argument("--include-browser", action="store_true", help="also add companies without a job-board API")
    ap.add_argument("--max", type=int, default=0, help="add at most N companies from a list")
    ap.add_argument("--dry-run", action="store_true", help="show what would be added, change nothing")
    ap.add_argument("--list", action="store_true", help="show the companies now configured")
    ap.add_argument("--remove", help="remove the company with exactly this name")
    a = ap.parse_args()

    cfg = settings.load()
    if a.list:
        for c in cfg["companies"]:
            print(f"{c['name']:<30} {c['source']:<10} {'off' if c.get('enabled', True) is False else 'on'}")
        print(f"{len(cfg['companies'])} companies")
    elif a.remove:
        keep = [c for c in cfg["companies"] if c["name"].casefold() != a.remove.casefold()]
        if len(keep) == len(cfg["companies"]):
            sys.exit(f"No company named '{a.remove}'")
        cfg["companies"] = keep
        save(cfg)
        print(f"removed {a.remove}")
    elif a.github:
        add_from_list(cfg, a.github, a.include_browser, a.max, a.dry_run)
    elif a.items:
        add_manual(cfg, a.items, a.dry_run)
    else:
        ap.print_help()


if __name__ == "__main__":
    main()