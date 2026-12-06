
"""Add one job from a URL using the poller's existing classifier and extractor.

Usage (from the project root):
    python website/addlink.py URL

Prints one JSON line:
    {"ok": true, "ready": bool, "rank": 1-5 or null, "job": {"company": ..., "title": ...}}
or:
    {"ok": false, "reason": "..."}
"""

import contextlib
import html.parser
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from poller import classifier, extractor, jobdb, llm_client, ranker  # noqa: E402
from resumegenerator.jobs import check_job  # noqa: E402


UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

MAX_CHARS = 12000


class _Text(html.parser.HTMLParser):
    """Extract visible page text and JobPosting JSON-LD blocks."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer"}
    BREAK = {
        "p", "br", "li", "div", "tr", "h1", "h2", "h3", "h4",
        "h5", "h6", "section",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.ld = []
        self.depth = 0
        self.in_ld = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "script" and "ld+json" in (attrs.get("type") or ""):
            self.in_ld = True
            self.ld.append("")
        elif tag in self.SKIP:
            self.depth += 1

        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag == "script" and self.in_ld:
            self.in_ld = False
        elif tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.in_ld:
            self.ld[-1] += data
        elif not self.depth:
            self.out.append(data)


def page_text(raw):
    parser = _Text()
    parser.feed(raw)

    visible = re.sub(r"[ \t\r\f]+", " ", "".join(parser.out))
    visible = re.sub(r"\n\s*\n+", "\n", visible).strip()

    return visible, [
        block.strip()
        for block in parser.ld
        if "JobPosting" in block
    ]


def check_url(url):
    """Allow only HTTP(S) URLs that do not resolve to private/local addresses."""

    parsed = urlparse(url)

    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("that is not an http(s) link")

    for info in socket.getaddrinfo(parsed.hostname, None):
        address = ipaddress.ip_address(info[4][0])

        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            raise ValueError(
                "that link points at a private or non-public address"
            )


def fetch(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        raw = response.read(3_000_000)
        charset = response.headers.get_content_charset() or "utf-8"

    return raw.decode(charset, "replace")


def fetch_browser(url):
    """Render JavaScript-heavy pages with Playwright."""

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()

        try:
            page = browser.new_page(user_agent=UA)
            page.goto(
                url,
                timeout=30000,
                wait_until="domcontentloaded",
            )

            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass

            page.wait_for_timeout(2000)
            return page.content()

        finally:
            browser.close()


def fetch_workable_job(url):
    """Retrieve a specific Workable posting using its public job-board API."""

    parsed = urlparse(url)

    if parsed.hostname not in ("apply.workable.com", "www.workable.com"):
        return None

    parts = [part for part in parsed.path.split("/") if part]

    # Expected URL:
    # https://apply.workable.com/<account>/j/<shortcode>
    if len(parts) < 3 or parts[1] != "j":
        return None

    account = parts[0]
    shortcode = parts[2]

    api_url = (
        "https://apply.workable.com/api/v1/widget/accounts/"
        f"{account}?details=true"
    )

    request = urllib.request.Request(
        api_url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )

    with urllib.request.urlopen(request, timeout=25) as response:
        payload = json.loads(
            response.read(5_000_000).decode("utf-8", "replace")
        )

    jobs = payload.get("jobs", [])

    job = next(
        (
            item
            for item in jobs
            if str(item.get("shortcode", "")).lower()
            == shortcode.lower()
        ),
        None,
    )

    if not job:
        raise ValueError(
            f"Workable posting {shortcode} was not found. "
            "It may have expired or been removed."
        )

    description_html = job.get("description") or ""
    description_text, _ = page_text(description_html)

    location = ""

    locations = job.get("locations") or []

    if locations:
        location_strings = []

        for loc in locations:
            parts = [
                loc.get("city"),
                loc.get("region"),
                loc.get("country"),
            ]

            location_string = ", ".join(
                str(value) for value in parts if value
            )

            if location_string:
                location_strings.append(location_string)

        location = "; ".join(location_strings)

    if not location:
        location_parts = [
            job.get("city"),
            job.get("state"),
            job.get("country"),
        ]

        location = ", ".join(
            str(value) for value in location_parts if value
        )

    company = payload.get("name") or account
    title = job.get("title") or ""

    fields = [
        f"Company: {company}",
        f"Job title: {title}",
        f"Location: {location}" if location else "",
        f"Employment type: {job.get('employment_type') or ''}",
        f"Department: {job.get('department') or ''}",
        f"Job description:\n{description_text}",
    ]

    visible_text = "\n\n".join(
        field for field in fields if field
    ).strip()

    structured_job = {
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": title,
        "description": description_text,
        "employmentType": job.get("employment_type"),
        "datePosted": job.get("published_on"),
        "hiringOrganization": {
            "@type": "Organization",
            "name": company,
        },
        "jobLocation": {
            "@type": "Place",
            "name": location,
        } if location else None,
        "url": url,
        "applicationUrl": job.get("application_url"),
        "identifier": {
            "@type": "PropertyValue",
            "value": shortcode,
        },
    }

    return visible_text, [
        json.dumps(structured_job, ensure_ascii=False)
    ]


def read_page(url, browser=False):
    """Return (visible_text, JobPosting JSON-LD)."""

    text, structured = "", []

    # Try Workable's public API first.
    if not browser:
        try:
            workable_result = fetch_workable_job(url)

            if workable_result:
                workable_text, workable_structured = workable_result

                if len(workable_text) >= 100 or workable_structured:
                    return workable_text, workable_structured

        except Exception as exc:
            print(
                f"   Workable API fallback: {exc}",
                file=sys.stderr,
            )

    # Ordinary HTML fetching.
    if not browser:
        try:
            text, structured = page_text(fetch(url))
        except Exception:
            pass

    # JavaScript/browser fallback.
    if browser or (len(text) < 500 and not structured):
        try:
            text, structured = page_text(fetch_browser(url))
        except Exception:
            pass

    return text, structured


def _make_email(url, text, structured):
    """Adapt fetched URL content to the email input expected by the models."""

    body = text[:MAX_CHARS]

    if structured:
        body += (
            "\n\nSTRUCTURED JOB DATA:\n"
            + "\n".join(structured)[:6000]
        )

    return {
        "id": "manual-link",
        "from_name": "Manual URL",
        "from_addr": "",
        "subject": f"Job posting at {url}",
        "received_at": "",
        "body_text": body,
        "urls": [
            {
                "url": url,
                "text": "Original job posting",
            }
        ],
    }


def _job_view(job):
    """Translate the extractor record to check_job's expected shape."""

    return {
        "company": job.get("company") or "",
        "title": job.get("job_title") or "",
        "description": job.get("job_desc") or "",
        "responsibilities": "\n".join(
            job.get("responsibilities") or []
        ),
        "requirements": "\n".join(
            job.get("requirements") or []
        ),
        "required_skills": job.get("required_skills") or [],
        "preferred_skills": job.get("preferred_skills") or [],
    }


def add(url):
    url = (url or "").strip()

    if not url:
        return {
            "ok": False,
            "reason": "provide a URL",
        }

    check_url(url)
    jobdb.init_db()

    canonical = jobdb.canonical_url(url)

    if any(
        jobdb.canonical_url(row["link"]) == canonical
        for row in jobdb.list_jobs()
    ):
        return {
            "ok": False,
            "reason": "that link is already in your jobs",
        }

    text, structured = read_page(url)

    if len(text) < 300 and not structured:
        text, structured = read_page(url, browser=True)

    if len(text) < 100 and not structured:
        return {
            "ok": False,
            "reason": (
                "could not retrieve the job description; "
                "the posting may have expired, the Workable API "
                "may be unavailable, or the site requires a browser session"
            ),
        }

    email = _make_email(url, text, structured)

    # Existing classifier.
    classification = classifier.classify(email)
    label = classification["label"]

    if label not in extractor.EXTRACT_LABELS:
        reason = (
            classification.get("reason")
            or f"classified as {label}"
        )

        return {
            "ok": False,
            "reason": (
                f"not classified as an extractable job: {reason}"
            ),
        }

    # Existing extractor.
    jobs = extractor.extract(email)

    if not jobs:
        return {
            "ok": False,
            "reason": (
                "the page was classified as job-related, "
                "but no specific job could be extracted"
            ),
        }

    if len(jobs) != 1:
        return {
            "ok": False,
            "reason": (
                f"the page appears to contain {len(jobs)} jobs; "
                "provide a direct link to one posting"
            ),
        }

    job = dict(jobs[0])

    job["link"] = job.get("link") or url
    job["source_email_id"] = "manual-link"

    if not job.get("company") or not job.get("job_title"):
        return {
            "ok": False,
            "reason": "the company or job title could not be extracted",
        }

    ready, _ = check_job(_job_view(job))

    job_id = jobdb.add_job_id(job)

    if job_id is None:
        return {
            "ok": False,
            "reason": (
                "a job with that company, title and link is already saved"
            ),
        }

    # Ranking is a bonus step: if it fails, the job is still saved.
    rank = None
    try:
        rank = ranker.rank_jobs([jobdb.get_job(job_id)])[0][1]
    except Exception as exc:
        print(f"   rank skipped: {exc}", file=sys.stderr)

    return {
        "ok": True,
        "ready": bool(ready),
        "rank": rank,
        "job": {
            "company": job["company"],
            "title": job["job_title"],
        },
    }


if __name__ == "__main__":
    try:
        with contextlib.redirect_stdout(sys.stderr):
            result = add(
                sys.argv[1] if len(sys.argv) > 1 else ""
            )

    except Exception as exc:
        result = {
            "ok": False,
            "reason": str(exc),
        }

    print(json.dumps(result, ensure_ascii=False))
