"""Fills the db with the paths of resumes and cover letters made before the db tracked them.

Usage (from sarasa/):
    python -m resumegenerator.backfill
"""
import json

from coverlettergenerator.core import OUT as LETTERS
from poller import config, jobdb
from .core import OUT as RESUMES


def backfill(folder, save):
    done = skipped = 0
    for f in sorted(folder.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            job_id = int(data["job"]["id"])
            pdf = data["files"]["pdf"]
        except (ValueError, KeyError, TypeError):
            print(f"skip {f.name}: not a generated file record")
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
        save(job_id, pdf, generated_at=data.get("generated_at"))
        done += 1
    print(f"{folder.name}: {done} recorded, {skipped} skipped")


def main():
    jobdb.init_db()
    backfill(RESUMES, jobdb.set_resume)
    backfill(LETTERS, jobdb.set_cover_letter)


if __name__ == "__main__":
    main()