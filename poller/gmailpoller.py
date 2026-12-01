"""Gmail poller. Handles one email at a time so Gmail is never hammered.

Per email: fetch -> pause -> skip social/forums -> handler(email) -> mark processed.

Usage (from sarasa/):
    python -m poller.gmailpoller --once --dry-run --limit 3   # safe test, writes nothing
    python -m poller.gmailpoller --once --backfill-days 14    # real run, then exit
    python -m poller.gmailpoller                              # keep polling

The handler is the classifier -> extractor -> jobdb chain. It takes an email dict and
returns the classification label (str) once the email is fully handled, or None to leave
it unprocessed. It may raise StopCycle to end the cycle early (e.g. model server down).
"""
import argparse
import base64
import json
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parseaddr

from bs4 import BeautifulSoup

from poller import config, jobdb
from poller.llm_client import ModelUnavailable
from poller import config, jobdb, progress

G = config.cfg["gmail"]
SCOPES = G["scopes"]
INBOX_QUERY = G["inbox_query"]
SKIP_LABELS = set(G["skip_labels"])
MAX_BODY_CHARS = G["max_body_chars"]
PAGE_SIZE = G["page_size"]
FETCH_DELAY = G["fetch_delay_seconds"]
MAX_RETRIES = G["max_retries"]
BACKOFF = G["backoff_seconds"]
URL_RE = re.compile(G["url_regex"])
TRAILING = G["trailing_punct"]
LINK_TEXT_CHARS = G["link_text_chars"]
HISTORY_LABEL = G["history_label"]
HISTORY_TYPES = G["history_types"]
FALLBACK_DAYS = G["fallback_days"]
SKIP_CLASS = G["skip_classification"]

CREDS_FILE = config.path("credentials")
TOKEN_FILE = config.path("token")
STATE_FILE = config.path("state")


class StopCycle(Exception):
    """Raised by a handler to end this poll cycle without advancing the cursor."""


# ---------- auth ----------

def get_service():
    # Imported lazily so the parsing helpers work without the Google libraries.
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDS_FILE, SCOPES)
            # WSL: print the URL instead of trying to open a browser; paste it into Windows.
            creds = flow.run_local_server(port=0, open_browser=False)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


# ---------- state (where we left off) ----------

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


# ---------- MIME parsing ----------

def _b64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _charset(part):
    for h in part.get("headers", []):
        if h["name"].lower() == "content-type":
            m = re.search(r"charset=\"?([\w-]+)", h["value"], re.I)
            if m:
                return m.group(1)
    return "utf-8"


def _decode(raw, charset):
    try:
        return raw.decode(charset, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


def _walk(part, out):
    if part.get("parts"):
        for p in part["parts"]:
            _walk(p, out)
        return
    mime = part.get("mimeType", "")
    data = part.get("body", {}).get("data")
    if data and mime in ("text/plain", "text/html"):
        out[mime].append(_decode(_b64(data), _charset(part)))


def html_to_text_and_links(html):
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "head"]):
        t.decompose()
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("http://", "https://")):
            links.append({"url": href, "text": a.get_text(" ", strip=True)[:LINK_TEXT_CHARS]})
    return soup.get_text("\n", strip=True), links


def _clean(text):
    text = text.replace("\r", "")
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def parse_message(msg):
    """Gmail API message (format=full) -> flat dict for the pipeline."""
    payload = msg.get("payload", {})
    headers = {h["name"].lower(): h["value"] for h in payload.get("headers", [])}
    bodies = {"text/plain": [], "text/html": []}
    _walk(payload, bodies)

    links, text = [], ""
    if bodies["text/html"]:
        text, links = html_to_text_and_links("\n".join(bodies["text/html"]))
    if bodies["text/plain"]:
        plain = "\n".join(bodies["text/plain"])
        if plain.strip():
            text = plain  # prefer the sender's plain text; links still come from the HTML
        links += [{"url": u.rstrip(TRAILING), "text": ""} for u in URL_RE.findall(plain)]

    seen, uniq = set(), []
    for l in links:
        if l["url"] not in seen:
            seen.add(l["url"])
            uniq.append(l)

    name, addr = parseaddr(headers.get("from", ""))
    received = (datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc).isoformat()
                if msg.get("internalDate") else None)
    return {
        "id": msg["id"],
        "thread_id": msg.get("threadId"),
        "from_name": name,
        "from_addr": addr.lower(),
        "subject": headers.get("subject", ""),
        "received_at": received,
        "labels": msg.get("labelIds", []),
        "has_unsubscribe": "list-unsubscribe" in headers,
        "body_text": _clean(text)[:MAX_BODY_CHARS],
        "urls": uniq,
    }


def skip_reason(email):
    """Skip only mail Gmail already labeled social/forums. The model decides the rest."""
    hit = SKIP_LABELS & set(email["labels"])
    return ", ".join(sorted(hit)) if hit else None


# ---------- Gmail calls (every call goes through _execute) ----------

def _execute(request):
    """Run a Gmail request, waiting and retrying on rate limits."""
    from googleapiclient.errors import HttpError

    for attempt in range(MAX_RETRIES + 1):
        try:
            return request.execute()
        except HttpError as e:
            limited = e.resp.status == 429 or (
                e.resp.status == 403 and "ratelimitexceeded" in str(e).lower())
            if not limited or attempt == MAX_RETRIES:
                raise
            wait = BACKOFF * (2 ** attempt)
            print(f"   Gmail rate limit hit, waiting {wait}s (retry {attempt + 1}/{MAX_RETRIES})...")
            time.sleep(wait)


def fetch_email(service, message_id):
    msg = _execute(service.users().messages().get(userId="me", id=message_id, format="full"))
    return parse_message(msg)


def _recent_ids(service, days):
    ids, token = [], None
    while True:
        r = _execute(service.users().messages().list(
            userId="me", q=f"{INBOX_QUERY} newer_than:{days}d",
            pageToken=token, maxResults=PAGE_SIZE))
        ids += [m["id"] for m in r.get("messages", [])]
        token = r.get("nextPageToken")
        if not token:
            break
    return list(reversed(ids))  # oldest first


def _history_ids(service, start_id):
    ids, token, latest = [], None, start_id
    while True:
        r = _execute(service.users().history().list(
            userId="me", startHistoryId=start_id, historyTypes=HISTORY_TYPES,
            labelId=HISTORY_LABEL, pageToken=token))
        for h in r.get("history", []):
            for m in h.get("messagesAdded", []):
                ids.append(m["message"]["id"])
        latest = r.get("historyId", latest)
        token = r.get("nextPageToken")
        if not token:
            break
    return list(dict.fromkeys(ids)), latest


# ---------- polling ----------

def poll_once(service, handler, backfill_days=0, dry_run=False, limit=None):
    from googleapiclient.errors import HttpError

    state = load_state()
    current = _execute(service.users().getProfile(userId="me"))["historyId"]

    if "history_id" not in state:
        ids = _recent_ids(service, backfill_days) if backfill_days else []
        new_history = current
    else:
        try:
            ids, new_history = _history_ids(service, state["history_id"])
        except HttpError as e:
            if e.resp.status != 404:
                raise
            print("History id expired; falling back to a recent-mail scan.")
            ids, new_history = _recent_ids(service, max(backfill_days, FALLBACK_DAYS)), current

    todo = [m for m in ids if not jobdb.is_processed(m)]
    print(f"[{datetime.now():%H:%M:%S}] Gmail returned {len(ids)} emails, {len(todo)} not yet processed")
    truncated = limit is not None and len(todo) > limit
    if limit is not None:
        todo = todo[:limit]
    bar = progress.Bar(len(todo))
    
    handled = skipped = failed = 0
    for n, mid in enumerate(todo, 1):
        with progress.email():
            try:
                with progress.stage("gmail fetch"):
                    email = fetch_email(service, mid)
            except HttpError as e:
                if e.resp.status == 404:  # deleted before we got to it
                    continue
                raise
            bar.show(n, f"{(email['subject'] or '')[:70]}\n   from {email['from_addr']} | "
                        f"{len(email['body_text'])} chars | {len(email['urls'])} links")
            with progress.stage("pause"):
                time.sleep(FETCH_DELAY)  # pacing: one email at a time

            reason = skip_reason(email)
            if reason:
                print(f"   skipped ({reason})")
                if not dry_run:
                    jobdb.mark_processed(mid, SKIP_CLASS, email["thread_id"])
                skipped += 1
                continue

            try:
                label = handler(email)
                handled += 1
                if label and not dry_run:
                    jobdb.mark_processed(mid, label, email["thread_id"])
            except (StopCycle, ModelUnavailable) as e:
                failed += 1
                print(f"Stopping this cycle: {e}")
                break
            except Exception as e:  # keep going; this one is retried next cycle
                failed += 1
                print(f"   handler failed: {type(e).__name__}: {e}")

    # Advance the cursor only if everything succeeded, so failures get retried.
    if not failed and not truncated and not dry_run:
        state["history_id"] = new_history
        save_state(state)
    print()
    progress.summary()
    print(f"Done: handled={handled} skipped={skipped} failed={failed}"
          + (" (dry run: nothing saved)" if dry_run else ""))

# ---------- handler wiring ----------

def placeholder_handler(email):
    """Used until the classifier/extractor exist. Prints the email and leaves it unprocessed."""
    print(f"   from {email['from_addr']} | {len(email['body_text'])} chars | {len(email['urls'])} links")
    return None


def build_handler(dry_run=False):
    try:
        from poller import pipeline
    except ModuleNotFoundError as e:
        if e.name != "poller.pipeline":
            raise
        print("(pipeline not built yet: using the placeholder handler)")
        return placeholder_handler
    pipeline.DRY_RUN = dry_run
    return pipeline.handle


def main():
    p = config.cfg["poller"]
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="poll one time and exit")
    ap.add_argument("--interval", type=int, default=p["interval_seconds"], help="seconds between polls")
    ap.add_argument("--backfill-days", type=int, default=p["backfill_days"], help="first run only")
    ap.add_argument("--dry-run", action="store_true", help="read-only: no database or cursor writes")
    ap.add_argument("--limit", type=int, help="handle at most N emails this cycle")
    ap.add_argument("--quiet", action="store_true", help="hide the per-stage detail lines")
    args = ap.parse_args()
    progress.set_verbose(not args.quiet)

    jobdb.init_db()
    service = get_service()
    handler = build_handler(args.dry_run)
    while True:
        try:
            poll_once(service, handler, args.backfill_days, args.dry_run, args.limit)
        except Exception as e:  # network blips shouldn't kill the loop
            print(f"Poll failed: {type(e).__name__}: {e}")
        if args.once:
            break
        print(f"Next check in {args.interval}s (Ctrl+C to stop)\n")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()