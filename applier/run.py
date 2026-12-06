"""Open a job's application page, get to the form, fill what is certain, then wait for you.

It clicks ONLY two kinds of thing: the button that opens the form (Apply, Apply manually...) and
"Sign in" with a login you saved. It NEVER clicks Submit, Next, Continue or Review.
Usage (from the project root):  python -m applier.run --job 42
"""
import argparse
import json
import os
import re
import signal
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from playwright.sync_api import sync_playwright  # noqa: E402

from applier import answers, forms, logins  # noqa: E402
from poller import jobdb  # noqa: E402

DATA, SYS = ROOT / "data", ROOT / "systemdata"
NEEDS_YOU = ("ask", "failed")
LOGIN_BTN = r"^(sign ?in|log ?in|login)\W*$"
TRIED = set()          # hosts where a saved login was already tried this run (never retry: lockouts)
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
        f["state"] = "review" if (f["source"] == "model" or f.get("fuzzy")) else "ok"
    elif f["type"] == "file":
        f.update(state="check", reason="I tried to attach the file but can't see it on the page. Look at the browser.")
    else:
        f.update(state="check", reason=f"The page shows {got!r} instead")


def finish(S):
    need = [f for f in S["fields"] if f["state"] in NEEDS_YOU]
    S["status"] = "needs_input" if need else "ready"
    S["message"] = (f"{len(need)} question(s) need you." if need else
                    "Filled. Review everything in the browser window and below, then press Submit yourself.")
    save(S)


def looks_like_form(fields):
    hits = sum(1 for f in fields if re.search(r"name|e-?mail|phone|resume|\bcv\b|linkedin", f["label"] or "", re.I))
    return len(fields) >= 3 and hits >= 2


def fill_page(page, S, ctx, fields):
    if ctx["files"] and not any(f["type"] == "file" for f in fields):
        dz = forms.find_dropzone(page)
        if dz:
            fields.append(dz)
    ctx["one_file"] = sum(f["type"] == "file" for f in fields) == 1
    for f in fields:
        answers.decide(f, ctx)
    S["fields"] = fields
    S.update(status="scanning", message="Filling in what I'm sure of...")
    save(S)
    for f in fields:
        if f["state"] in ("ok", "review") and f["answer"] is not None and f["source"] != "page":
            put(page, f, ctx["files"])
    finish(S)


def remove_job(job, why):
    """Archive the row, then delete it. Never deletes a job you marked as applied."""
    if job.get("applied"):
        return False
    with open(DATA / "removed_jobs.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"t": time.time(), "why": why, "job": job}, default=str, ensure_ascii=False) + "\n")
    con = sqlite3.connect(DATA / "jobs.db", timeout=15)
    try:
        n = con.execute("delete from jobs where id = ?", (job["id"],)).rowcount
        con.commit()
    finally:
        con.close()
    return n == 1


def closed_reason(info, status):
    if status in (404, 410):
        return f"HTTP {status}"
    m = forms.CLOSED.search(info["text"])
    return m.group(0) if m else None


def try_login(page):
    """Returns (outcome, message). Outcome: 'done' (tried), 'need' (you must do it)."""
    info = forms.login_form(page, LOGIN_BTN)
    if info.get("passwords", 0) > 1:
        return "need", "This looks like account creation (two password fields). Create the account or sign in yourself, then press Rescan."
    host = logins.host(page.url)
    creds = logins.lookup(page.url)
    if not creds:
        return "need", (f"Login needed on {host}. Sign in in the browser window (the session is remembered), "
                        "or save it once with: python -m applier.logins add. Then press Rescan.")
    if not info.get("go"):
        return "need", f"I couldn't find the Sign in button on {host}. Sign in yourself, then press Rescan."
    if host in TRIED:
        return "need", f"My saved login for {host} didn't get through. Sign in yourself, then press Rescan."
    TRIED.add(host)
    try:
        if info.get("user"):
            page.locator('[data-sarasa-id="login_user"]').fill(creds["username"], timeout=3000)
        page.locator('[data-sarasa-id="login_pw"]').fill(creds["password"], timeout=3000)
        page.locator('[data-sarasa-id="login_go"]').click(timeout=4000)
        page.wait_for_timeout(4000)
    except Exception:
        return "need", f"Signing in on {host} didn't work. Sign in yourself, then press Rescan."
    return "done", ""


def prepare(browser, S, ctx, job, first=False, status=None):
    """Get to the form: login if needed, find the Apply button, follow it. Returns 'filled', 'wait' or 'removed'."""
    S.update(status="scanning", message="Reading the page...")
    save(S)
    for step in range(4):
        page = browser.pages[-1]
        page.wait_for_timeout(1500)
        S["url"] = page.url
        info = forms.look(page)
        if info["password"]:
            outcome, msg = try_login(page)
            if outcome == "done":
                S["message"] = "Signed in. Looking for the form..."
                save(S)
                continue
            S.update(status="needs_input", message=msg)
            save(S)
            return "wait"
        fields = forms.scan(page)
        if looks_like_form(fields):
            fill_page(page, S, ctx, fields)
            return "filled"
        button = forms.open_button(page)
        if first and step == 0 and not button and len(fields) < 3:
            why = closed_reason(info, status)
            if why:
                gone = remove_job(job, why)
                S.update(status="removed", message=(f"This posting is closed ({why}). Removed from your jobs." if gone else
                                                    f"This posting looks closed ({why}), but the job was kept (already applied, or not found)."))
                save(S)
                return "removed" if gone else "wait"
        if not button:
            break
        S["message"] = f"Clicking '{button}' to open the form..."
        save(S)
        try:
            page.locator('[data-sarasa-id="open0"]').first.click(timeout=4000)
        except Exception:
            break
        page.wait_for_timeout(3000)
    S.update(status="needs_input", message="I can't see an application form here. Open it in the browser window "
             "(log in or solve any captcha yourself), then press Rescan.")
    save(S)
    return "wait"


def handle(browser, S, ctx, job, data):
    page = browser.pages[-1]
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
            f.update(answer=val, source="you", fuzzy=False)
        else:
            v = answers.fit(f, val)
            if v is None or v == "":
                f.update(state="ask", reason="That isn't a valid answer for this field")
                continue
            f.update(answer=v, source="you", fuzzy=False)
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
        prepare(browser, S, ctx, job)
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

    outcome = "wait"
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch_persistent_context(str(SYS / "apply_profile"), headless=False, no_viewport=True)
            page = browser.pages[0] if browser.pages else browser.new_page()
            try:
                resp = page.goto(link, timeout=45000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                outcome = prepare(browser, S, ctx, job, first=True, status=resp.status if resp else None)
            except Exception as exc:
                S.update(status="needs_input", message=f"Couldn't read the page ({exc}). Open the form yourself, then press Rescan.")
                save(S)
            while outcome != "removed" and browser.pages:
                try:
                    browser.pages[-1].wait_for_timeout(1500)
                    data = take_inbox()
                    if data:
                        handle(browser, S, ctx, job, data)
                except Exception as exc:
                    if "closed" in str(exc).lower() or not browser.pages:
                        break
                    S["message"] = f"Problem: {str(exc)[:200]}"
                    save(S)
            try:
                browser.close()
            except Exception:
                pass
    finally:
        if S["status"] != "removed":
            S.update(status="closed", message="Browser closed.")
        save(S)


if __name__ == "__main__":
    main()