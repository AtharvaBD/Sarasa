"""Fills the db with the paths of resumes that were generated before the db tracked them.

Usage (from sarasa/):
    python -m resumegenerator.backfill
"""
import json

from poller import config, jobdb
from .core import OUT


def main():
    jobdb.init_db()
    done = skipped = 0
    for f in sorted(OUT.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            job_id = int(data["job"]["id"])
            files = data.get("files") or {}
            pdf = files["pdf"]
        except (ValueError, KeyError, TypeError):
            print(f"skip {f.name}: not a resume file")
            skipped += 1
            continue
        if not jobdb.get_job(job_id):
            print(f"skip {f.name}: job #{job_id} is not in the db")
            skipped += 1
            continue
        if not (config.ROOT / pdf).exists():
            print(f"skip {f.name}: {pdf} is missing")
            skipped += 1
            continue
        cover = files.get("cover_letter")
        if cover and not (config.ROOT / cover).exists():
            cover = None
        jobdb.set_resume(job_id, pdf, cover, generated_at=data.get("generated_at"))
        done += 1
    print(f"{done} recorded, {skipped} skipped")


if __name__ == "__main__":
    main()