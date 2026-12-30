"""Make cover letters.

  python -m coverlettergenerator.generator --job 42            # one job, skips the validity check
  python -m coverlettergenerator.generator --auto --limit 5    # valid jobs that have no letter yet
"""
import argparse
import sys

from poller import llm_client
from resumegenerator import core as resume
from resumegenerator.jobs import check_job, load_jobs

from . import core


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--auto", action="store_true", help="go through all jobs that pass the validity check")
    ap.add_argument("--job", help="generate for this job id, even if it would fail the check")
    ap.add_argument("--limit", type=int, help="with --auto: at most N jobs")
    ap.add_argument("--force", action="store_true", help="with --auto: redo jobs that already have a letter")
    ap.add_argument("--dry-run", action="store_true", help="print the letter, save and log nothing")
    a = ap.parse_args()
    if bool(a.auto) == bool(a.job):
        ap.error("use exactly one of --auto or --job ID")

    s = core.settings()
    try:
        profile = resume.load_profile()
    except FileNotFoundError as e:
        sys.exit(str(e))
    jobs = load_jobs()
    if a.job:
        todo = [j for j in jobs if str(j["id"]) == str(a.job)]
        if not todo:
            sys.exit(f"No job with id {a.job}")
    else:
        todo = [j for j in jobs
                if check_job(j, s["min_chars"])[0] and (a.force or not core.existing(j))]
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
        where = f" -> {out['files']['pdf']}" if out.get("files") else ""
        print(f"{label}: ok{where}", flush=True)
        for problem in out["problems"]:
            print(f"    check {problem}")
        if a.dry_run:
            print("\n" + core.render_text(core.assemble(profile, job, out)) + "\n")
    sys.exit(1 if failed and a.job else 0)


if __name__ == "__main__":
    main()