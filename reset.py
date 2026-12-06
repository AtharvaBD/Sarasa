"""Hard reset for Sarasa. Deletes data you choose, after asking, and double-checks the important ones.

Usage (from the project root):
    python reset.py --dry-run     # list what would be deleted, delete nothing
    python reset.py               # interactive reset
"""
import argparse
import shutil
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
SYS = ROOT / "systemdata"
OUT = ROOT / "output_resume"
BUSY = "poller.gmailpoller|scraper.run|llm.trainers|resumegenerator|llm.setup"
RECREATE = [DATA / "resumes", DATA / "training", OUT]   # empty folders the code expects


def g(base, *patterns):
    found = []
    for pat in patterns:
        found += sorted(base.glob(pat))
    return found


def contents(folder):
    return sorted(folder.iterdir()) if folder.is_dir() else []


def size(path):
    try:
        if path.is_file() or path.is_symlink():
            return path.lstat().st_size
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    except OSError:
        return 0


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def job_count(db):
    try:
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as c:
            return c.execute("select count(*) from jobs").fetchone()[0]
    except Exception:
        return None


def sarasa_models():
    try:
        out = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=15).stdout
    except Exception:
        return []
    names = [l.split()[0] for l in out.splitlines()[1:] if l.split()]
    return [n for n in names if n.startswith("sarasa-")]


def build_categories():
    dbs = g(DATA, "*.db", "*.sqlite", "*.sqlite3")
    db_files = dbs + g(DATA, "*.db-wal", "*.db-shm", "*.db-journal", "*.sqlite-wal", "*.sqlite-shm")
    cats = [
        dict(key="jobs", title="Jobs database and poller memory", danger=True,
             paths=db_files + g(DATA, "*cursor*", "poller_state.json", "jobs.csv"),
             note="Every saved job, rank, applied mark and the Gmail cursor (poller_state.json). The poller will rescan mail."),
        dict(key="resumes", title="Generated resumes and cover letters", danger=False,
             paths=contents(DATA / "resumes") + contents(OUT),
             note="Can be regenerated from your jobs and profile (unless you also delete jobs)."),
        dict(key="logs", title="Logs", danger=False,
             paths=g(DATA, "classifier_log.jsonl", "*.log"),
             note="Classifier verdict log and other logs."),
        dict(key="labels", title="Training labels, runs, adapters and logged model calls", danger=True,
             paths=[DATA / "training", DATA / "llm_calls.jsonl"],
             note="Your hand-made labels cannot be recovered. Without llm_calls.jsonl there is nothing left to label."),
        dict(key="models", title="Trained Ollama models (sarasa-*)", danger=True,
             paths=[], models=sarasa_models(),
             note="Retraining takes hours. Base models (qwen2.5 etc.) are NOT touched."),
        dict(key="token", title="Google sign-in token", danger=False,
             paths=g(SYS, "token*"),
             note="You just sign in to Google again on the next poller run."),
        dict(key="credentials", title="Google OAuth client file (credentials.json)", danger=True,
             paths=[SYS / "credentials.json"],
             note="You must download a new one from Google Cloud Console."),
        dict(key="browser", title="Browser profile (signed-in sessions, e.g. Handshake)", danger=False,
             paths=[p for p in contents(SYS) if p.is_dir()],
             note="Run `python -m poller.linkresolver --login` to sign in again."),
        dict(key="profile", title="Your profile (systemdata/profile.json)", danger=True,
             paths=[SYS / "profile.json"],
             note="The only source of facts for resumes and ranking. It cannot be regenerated."),
        dict(key="logins", title="Saved site logins (logins.json)", danger=True,
             paths=[SYS / "logins.json"],
             note="Plain-text passwords for job sites. You would have to add them again."),
        dict(key="answers", title="Saved application answers (answers.json)", danger=True,
             paths=[SYS / "answers.json", SYS / "answers_vec.json"],
             note="Answers you typed to application questions. They cannot be regenerated."),        
    ]
    for c in cats:
        c["paths"] = [p for p in dict.fromkeys(c["paths"]) if p.exists() or p.is_symlink()]
    claimed = {p for c in cats for p in c["paths"]}
    claimed |= {DATA / "resumes", DATA / "training"}
    # Your own backups are never offered for deletion.
    other = [p for p in contents(DATA)
             if p not in claimed and ".backup" not in p.name and not p.name.endswith("_old.jsonl")
             and "_old." not in p.name]
    cats.insert(5, dict(key="other", title="Other files in data/", danger=False, paths=other,
                        note="Anything in data/ not matched above. Backups (*.backup*) are never listed."))
    return cats

def describe(c):
    lines = []
    for p in c["paths"]:
        extra = ""
        if p.suffix in (".db", ".sqlite", ".sqlite3"):
            n = job_count(p)
            extra = f", {n} jobs" if n is not None else ""
        lines.append(f"    {p.relative_to(ROOT)}  ({human(size(p))}{extra})")
    for m in c.get("models", []):
        lines.append(f"    ollama model {m}")
    return lines


def is_empty(c):
    return not c["paths"] and not c.get("models")


def busy():
    try:
        out = subprocess.run(["pgrep", "-af", BUSY], capture_output=True, text=True).stdout
    except FileNotFoundError:
        return []
    return [l for l in out.splitlines() if l.strip()]


def inside_root(p):
    return p.parent.resolve() == ROOT or ROOT in p.parent.resolve().parents


def remove(p):
    if not inside_root(p):
        raise RuntimeError(f"refusing to delete outside the project: {p}")
    if p.is_symlink() or p.is_file():
        p.unlink()
    elif p.is_dir():
        shutil.rmtree(p)


def backup(chosen):
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = Path.home() / f"sarasa_backup_{stamp}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for c in chosen:
            if c["key"] == "browser":
                continue                      # large, and just sessions
            for p in c["paths"]:
                files = [p] if p.is_file() else [f for f in p.rglob("*") if f.is_file()]
                for f in files:
                    z.write(f, f.relative_to(ROOT))
    return target


def main():
    ap = argparse.ArgumentParser(description="Hard reset for Sarasa")
    ap.add_argument("--dry-run", action="store_true", help="list what would be deleted, delete nothing")
    args = ap.parse_args()

    if not args.dry_run and not sys.stdin.isatty():
        sys.exit("reset.py is interactive. Run it from a terminal.")

    running = busy()
    if running and not args.dry_run:
        print("Stop these first (use Stop on the website, or kill them):")
        print("\n".join("  " + l for l in running))
        sys.exit(1)

    cats = [c for c in build_categories() if not is_empty(c)]
    if not cats:
        print("Nothing to reset.")
        return

    print(f"\nSarasa hard reset  ({ROOT})\n")
    for c in cats:
        tag = "  [IMPORTANT]" if c["danger"] else ""
        print(f"- {c['title']}{tag}")
        print("\n".join(describe(c)))
        print(f"    note: {c['note']}\n")
    if args.dry_run:
        print("Dry run: nothing was deleted.")
        return

    print("Choose what to delete. Press Enter to keep anything.\n")
    chosen = []
    for c in cats:
        print(f"{c['title']}")
        print("\n".join(describe(c)))
        print(f"  note: {c['note']}")
        if c["danger"]:
            ans = input(f'  IMPORTANT. Type "{c["key"]}" to delete this, anything else keeps it: ').strip()
            ok = ans == c["key"]
        else:
            ok = input("  Delete? [y/N]: ").strip().lower() == "y"
        print("  -> will delete\n" if ok else "  -> keeping\n")
        if ok:
            chosen.append(c)

    if not chosen:
        print("Nothing selected. Nothing deleted.")
        return

    print("About to delete:")
    for c in chosen:
        print(f"  - {c['title']}")
    total = sum(size(p) for c in chosen for p in c["paths"])
    print(f"  ({human(total)} on disk, plus any Ollama models)\n")

    if input("Make a backup zip of this first (saved in your home folder)? [Y/n]: ").strip().lower() != "n":
        try:
            print(f"Backup saved: {backup(chosen)}")
            print("It may contain credentials and personal data. Keep it private.\n")
        except Exception as exc:
            print(f"Backup failed: {exc}")
            if input("Continue WITHOUT a backup? Type 'yes': ").strip() != "yes":
                print("Cancelled. Nothing deleted.")
                return

    if input('Last check. This cannot be undone. Type RESET to delete: ').strip() != "RESET":
        print("Cancelled. Nothing deleted.")
        return

    failed = []
    for c in chosen:
        for p in c["paths"]:
            try:
                remove(p)
                print(f"deleted {p.relative_to(ROOT)}")
            except Exception as exc:
                failed.append(f"{p.relative_to(ROOT)}: {exc}")
        for m in c.get("models", []):
            r = subprocess.run(["ollama", "rm", m], capture_output=True, text=True)
            print(f"removed model {m}" if r.returncode == 0 else f"could not remove {m}: {r.stderr.strip()}")
            if r.returncode != 0:
                failed.append(m)

    for d in RECREATE:
        d.mkdir(parents=True, exist_ok=True)

    print("\nDone." + (f" {len(failed)} item(s) failed:" if failed else ""))
    for f in failed:
        print("  " + f)

    keys = {c["key"] for c in chosen}
    print("\nNext steps:")
    if "jobs" in keys:
        print("  - The database is recreated on the next run (python -m poller.jobdb count).")
    if "models" in keys:
        print("  - config.json may still name a deleted model. Reset each role, e.g.:")
        print("      python -m llm.trainers.common.switch email_classifier qwen2.5:7b-instruct")
        print("      python -m llm.setup")
    if "credentials" in keys:
        print("  - Put a new Google OAuth client file at systemdata/credentials.json.")
    if "token" in keys or "credentials" in keys:
        print("  - The next poller run prints a Google sign-in URL to open in your browser.")
    if "profile" in keys:
        print("  - Recreate systemdata/profile.json (ranking and resumes need it).")
    print("  - Restart the website if it is open, then run: python setup/check.py")


if __name__ == "__main__":
    main()