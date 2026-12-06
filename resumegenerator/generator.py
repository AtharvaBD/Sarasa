"""Make resumes (and cover letters when a job asks for one).

  python -m resumegenerator.generator --auto --limit 5   # every valid job that has no resume yet
  python -m resumegenerator.generator --job 42           # one job, skips the validity check
"""
import argparse
import sys

from poller import config, llm_client

from . import core
from .jobs import check_job, load_jobs, safe_id


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--auto", action="store_true", help="go through all jobs that pass the validity check")
    ap.add_argument("--job", help="generate for this job id, even if it would fail the check")
    ap.add_argument("--limit", type=int, help="with --auto: at most N jobs")
    ap.add_argument("--force", action="store_true", help="with --auto: redo jobs that already have a resume")
    ap.add_argument("--dry-run", action="store_true", help="print the resume, save and log nothing")
    a = ap.parse_args()
    if bool(a.auto) == bool(a.job):
        ap.error("use exactly one of --auto or --job ID")

    s = core.settings()
    try:
        profile = core.load_profile()
    except FileNotFoundError as e:
        sys.exit(str(e))
    jobs = load_jobs()
    if a.job:
        todo = [j for j in jobs if str(j["id"]) == str(a.job)]
        if not todo:
            sys.exit(f"No job with id {a.job}")
    else:
        def has_resume(j):
            return bool(j["resume_path"]) and (config.ROOT / j["resume_path"]).exists()

        todo = [j for j in jobs if check_job(j, s["min_chars"])[0] and (a.force or not has_resume(j))]
        if a.limit:
            todo = todo[:a.limit]
    print(f"{len(todo)} job(s) to do with {s['model']}", flush=True)

    failed = 0
    for n, job in enumerate(todo, 1):
        label = f"[{n}/{len(todo)}] {job['company']} - {job['title']}"
        try:
            out = core.generate(job, profile, s, save=not a.dry_run)
        except llm_client.ModelUnavailable as e:
            sys.exit(f"{label}: Ollama problem: {e}\nStart it with: python -m llm.setup")
        except (llm_client.InputTooLong, ValueError, KeyError) as e:
            failed += 1
            print(f"{label}: failed ({e})", file=sys.stderr, flush=True)
            continue
        warn = f", {len(out['problems'])} warning(s)" if out["problems"] else ""
        where = f" -> {out['files']['pdf']}" if out.get("files") else ""
        print(f"{label}: ok{warn}{where}", flush=True)
        if a.dry_run:
            print(core.render_markdown(core.assemble(profile, out, job), out["cover_letter"]))
    sys.exit(1 if failed and a.job else 0)


if __name__ == "__main__":
    main()