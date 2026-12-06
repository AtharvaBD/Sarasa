"""Open a job's application page, fill what is certain, then wait for you.

NEVER clicks Submit, Next or Apply. It only fills, selects, checks and uploads.
Usage (from the project root):  python -m applier.run --job 42
"""
import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from playwright.sync_api import sync_playwright  # noqa: E402

from applier import answers, forms  # noqa: E402
from poller import jobdb  # noqa: E402

DATA, SYS = ROOT / "data", ROOT / "systemdata"
NEEDS_YOU = ("ask", "failed")
DIR = None


def write(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False))
    os.replace(tmp, path)


def save(S):
    S["updated_at"] = time.time()
    write(DIR / "session.json", S)


def take_inbox():
    p = DIR / "inbox.json"
    try:
        data = json.loads(p.read_text())
    except FileNotFoundError:
        return None
    except Exception:
        data = None
    try:
        p.unlink()
    except FileNotFoundError:
        pass
    return data


def feedback(S, f, proposed):
    with open(DATA / "applier_feedback.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.time(), "job_id": S["job_id"], "label": f["label"], "type": f["type"],
                             "options": f.get("options"), "proposed": proposed, "final": f["answer"]},
                            ensure_ascii=False) + "\n")


def put(page, f, files):
    val = files.get(f["answer"]) if f["type"] == "file" else f["answer"]
    try:
        forms.fill(page, f, val)
        ok, got = forms.check(page, f, val)
    except Exception as exc:
        f.update(state="failed", reason=f"Could not fill this automatically ({type(exc).__name__}). "
                                        "Fill it in the browser or answer here.")
        return
    if ok:
        f["state"] = "review" if f["source"] == "model" else "ok"
    else:
        f.update(state="check", reason=f"The page shows {got!r} instead")


def finish(S):
    need = [f for f in S["fields"] if f["state"] in NEEDS_YOU]
    S["status"] = "needs_input" if need else "ready"
    S["message"] = (f"{len(need)} question(s) need you." if need else
                    "Filled. Review everything in the browser window and below, then press Submit yourself.")
    save(S)


def scan_fill(page, S, ctx):
    S.update(status="scanning", message="Reading the form...")
    save(S)
    S["url"] = page.url
    fields = forms.scan(page)
    for f in fields:
        answers.decide(f, ctx)
    S["fields"] = fields
    if len(fields) < 3:
        S.update(status="needs_input", message="I can't see an application form here. Open the form in the browser "
                 "window (log in or solve any captcha yourself), then press Rescan.")
        save(S)
        return
    for f in fields:
        if f["state"] in ("ok", "review") and f["answer"] is not None and f["source"] != "page":
            put(page, f, ctx["files"])
    finish(S)


def handle(page, S, ctx, data):
    by_id = {f["id"]: f for f in S["fields"]}
    for fid, val in (data.get("answers") or {}).items():
        f = by_id.get(fid)
        if not f:
            continue
        before = f.get("answer")
        if f["type"] == "file":
            if val == "none":
                f.update(answer=None, state="blank", reason="Left empty by you")
                continue
            if val not in ("resume", "cover") or not ctx["files"].get(val):
                f.update(state="ask", reason="That file doesn't exist for this job")
                continue
            f.update(answer=val, source="you")
        else:
            v = answers.fit(f, val)
            if v is None or v == "":
                f.update(state="ask", reason="That isn't a valid answer for this field")
                continue
            f.update(answer=v, source="you")
        put(page, f, ctx["files"])
        if f["state"] == "review":
            f["state"] = "ok"
        feedback(S, f, before)
        if fid in (data.get("remember") or []) and f["label"] and f["type"] != "file":
            bank = answers.load_bank()
            bank[answers.norm(f["label"])] = f["answer"]
            answers.save_bank(bank)
            ctx["bank"] = bank
    if data.get("rescan"):
        scan_fill(page, S, ctx)
    else:
        finish(S)


def main():
    global DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--job", type=int, required=True)
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))

    row = jobdb.get_job(args.job)
    if not row:
        sys.exit(f"no job {args.job}")
    job = dict(row)
    cfg = json.loads((ROOT / "poller" / "config.json").read_text())
    try:
        profile = json.loads((SYS / "profile.json").read_text())
    except Exception:
        sys.exit("systemdata/profile.json is missing or unreadable")

    title = job.get("job_title") or job.get("title") or ""
    desc = job.get("job_desc") or job.get("description") or ""
    link = job.get("link") or ""
    if not link.startswith("http"):
        sys.exit("this job has no web link")

    files = {}
    for token, col in (("resume", "resume_path"), ("cover", "cover_letter_path")):
        p = ROOT / (job.get(col) or "")
        if job.get(col) and p.is_file():
            files[token] = str(p)
    ctx = {"profile": profile, "bank": answers.load_bank(), "cfg": cfg, "files": files,
           "job_text": f"{title} at {job.get('company', '')}\n{desc}"}

    DIR = DATA / "applications" / str(args.job)
    DIR.mkdir(parents=True, exist_ok=True)
    S = {"job_id": args.job, "url": link, "title": title, "company": job.get("company", ""),
         "status": "scanning", "message": "Opening the page...", "fields": [],
         "files": {k: Path(v).name for k, v in files.items()}}
    save(S)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch_persistent_context(str(SYS / "apply_profile"), headless=False, no_viewport=True)
            page = browser.pages[0] if browser.pages else browser.new_page()
            try:
                page.goto(link, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                scan_fill(browser.pages[-1], S, ctx)
            except Exception as exc:
                S.update(status="needs_input", message=f"Couldn't read the page ({exc}). Open the form yourself, then press Rescan.")
                save(S)
            while browser.pages:
                try:
                    browser.pages[-1].wait_for_timeout(1500)
                    data = take_inbox()
                    if data:
                        handle(browser.pages[-1], S, ctx, data)
                except Exception as exc:
                    if "closed" in str(exc).lower() or not browser.pages:
                        break
                    S["message"] = f"Problem: {str(exc)[:200]}"
                    save(S)
    finally:
        S.update(status="closed", message="Browser closed.")
        save(S)


if __name__ == "__main__":
    main()