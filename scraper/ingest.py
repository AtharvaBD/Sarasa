"""Takes one scraped posting through the extractor and saves it.

Skips the classifier: these postings come from career sites, so they are known to be jobs.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "website"))

from poller import extractor, jobdb  # noqa: E402
from resumegenerator.jobs import check_job  # noqa: E402
import addlink  # noqa: E402  (reuses its page reader and its email/job adapters)


def ingest(posting, description, source):
    """Returns (status, detail). status is 'saved', 'skipped' or 'failed'."""
    link = posting["link"]
    text, structured = "", []

    if description and len(description) >= 100:
        head = [f"Company: {posting['company']}", f"Job title: {posting['title']}"]
        if posting.get("location"):
            head.append(f"Location: {posting['location']}")
        text = "\n".join(head) + "\n\n" + description
    else:
        text, structured = addlink.read_page(link)
        if len(text) < 300 and not structured:
            text, structured = addlink.read_page(link, browser=True)

    if len(text) < 100 and not structured:
        return "failed", "could not read the posting"

    jobs = extractor.extract(addlink._make_email(link, text, structured))
    if len(jobs) != 1:
        return "failed", f"extractor found {len(jobs)} jobs"

    job = dict(jobs[0])
    job["company"] = posting["company"]
    job["job_title"] = job.get("job_title") or posting["title"]
    job["location"] = job.get("location") or posting.get("location") or None
    job["link"] = link
    job["source_email_id"] = "scraper"
    job["source"] = source

    job_id = jobdb.add_job_id(job)
    if job_id is None:
        return "skipped", "already saved"
    ready, _ = check_job(addlink._job_view(job))
    return "saved", f"#{job_id}" + ("" if ready else " (too thin for a resume)")