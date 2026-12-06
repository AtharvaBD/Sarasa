"""Finds internship and co-op postings at the companies in companies.json and saves them.

  python -m scraper.run --dry-run            # list what is new, save nothing
  python -m scraper.run --limit 5            # save at most 5 new postings
  python -m scraper.run --company boeing     # one company (also runs it if it is disabled)
  python -m scraper.run --company boeing --show   # watch the browser (needed for Google sign-in)

Add companies with: python -m scraper.addcompany --help
"""
import argparse
import sys
import time

from poller import jobdb, llm_client, ranker

from . import ashby, browser, filters, greenhouse, ingest, lever, settings, workday

SOURCES = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "workday": workday, "browser": browser}


def run(a):
    cfg = settings.load()
    title_ok = filters.TitleFilter(cfg["filters"]["include"], cfg["filters"]["exclude"]).ok
    companies = cfg["companies"]
    if a.company:
        companies = [c for c in companies if a.company.lower() in c["name"].lower()]
        if not companies:
            sys.exit(f"No company matching '{a.company}' in companies.json")

    jobdb.init_db()
    seen = {jobdb.canonical_url(r["link"]) for r in jobdb.list_jobs() if r["link"]}

    todo = []
    for c in companies:
        if c.get("enabled", True) is False and not a.company:
            print(f"{c['name']}: disabled ({c.get('note', 'no reason given')})")
            continue
        source = SOURCES.get(c["source"])
        if not source:
            print(f"{c['name']}: unknown source '{c['source']}'")
            continue
        if "FILL_IN" in str(c.get("site", "")):
            print(f"{c['name']}: fill in 'site' in companies.json first")
            continue
        try:
            found = list(source.list_postings(c, title_ok))
        except Exception as e:
            print(f"{c['name']}: could not list postings ({e})")
            continue
        new = []
        for p in found:
            key = jobdb.canonical_url(p["link"])
            if key not in seen:
                seen.add(key)
                new.append(p)
        print(f"{c['name']}: {len(found)} matching, {len(new)} new")
        todo += [(c, p) for p in new]

    if a.limit:
        todo = todo[:a.limit]
    if a.dry_run:
        for c, p in todo:
            print(f"  {p['company']} | {p['title']} | {p['location'] or '-'}\n    {p['link']}")
        print(f"{len(todo)} new posting(s); nothing saved")
        return

    counts = {"saved": 0, "skipped": 0, "failed": 0}
    for n, (c, p) in enumerate(todo, 1):
        label = f"[{n}/{len(todo)}] {p['company']} - {p['title']}"
        try:
            description = p["fetch"]()
            status, detail = ingest.ingest(p, description, f"scraper:{c['source']}")
        except llm_client.ModelUnavailable as e:
            sys.exit(f"{label}: Ollama problem: {e}\nStart it with: python -m llm.setup")
        except Exception as e:
            status, detail = "failed", str(e)
        counts[status] += 1
        print(f"{label}: {status} {detail}", flush=True)
        time.sleep(0.5)

    if counts["saved"]:
        try:
            print(f"ranked {ranker.rank_new()} job(s)")
        except Exception as e:
            print(f"rank skipped: {e}")
    print(f"{counts['saved']} saved, {counts['skipped']} skipped, {counts['failed']} failed")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="list new postings, save and rank nothing")
    ap.add_argument("--limit", type=int, help="save at most N new postings")
    ap.add_argument("--company", help="only companies whose name contains this text")
    ap.add_argument("--show", action="store_true", help="show the browser window (needed for Google sign-in)")
    a = ap.parse_args()

    browser.configure(show=a.show)
    try:
        run(a)
    finally:
        browser.shutdown()


if __name__ == "__main__":
    main()