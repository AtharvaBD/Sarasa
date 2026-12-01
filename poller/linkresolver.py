"""Link resolver: opens a link in a real browser (Playwright) and returns the page it leads to.

If the page it lands on is thin (a redirect hop, an interstitial, a "view job" landing page),
it looks for the real posting:
  1. a single link whose text says "apply" / "view job"
  2. an "Apply externally"-style button that opens a new tab
  3. the model picks the most likely link from the page

Usage (from sarasa/):
    python -m poller.linkresolver --login                  # one-time Handshake sign-in (needs a GUI: WSLg)
    python -m poller.linkresolver <url> "Company Job Title"
"""
import atexit
import ipaddress
import json
import re
import sys
import time
from urllib.parse import urlparse

from poller import config, llm_client, progress

R = config.cfg["resolver"]
MODEL = R["model"]
PROFILE_DIR = config.path("browser_profile")
HEADLESS = R["headless"]
TIMEOUT_MS = R["timeout_ms"]
IDLE_MS = R["networkidle_timeout_ms"]
POPUP_MS = R["popup_timeout_ms"]
PAGE_DELAY = R["page_delay_seconds"]
MIN_PAGE_CHARS = R["min_page_chars"]
PAGE_TEXT_CHARS = R["page_text_chars"]
MAX_PAGE_LINKS = R["max_page_links"]
MAX_CANDIDATES = R["max_candidates"]
CAND_TEXT = R["candidate_text_chars"]
LLM_LINK_CHARS = R["llm_link_chars"]
LLM_BODY_CHARS = R["llm_body_chars"]
LOGIN_URL = R["login_url"]
USER_AGENT = R["user_agent"]
BLOCKED = set(R["blocked_resource_types"])
CLICK_BUTTONS = R["click_apply_buttons"]
APPLY_RE = re.compile(R["apply_regex"], re.I)
BUTTON_RE = re.compile(R["apply_button_regex"], re.I)
LOGIN_RE = re.compile(R["login_url_regex"], re.I)
JUNK_HOSTS = tuple(R["junk_hosts"])
JUNK_RE = re.compile(R["junk_url_regex"], re.I)

PICK_SCHEMA = {
    "type": "object",
    "properties": {"reason": {"type": "string"}, "choice": {"type": "integer"}},
    "required": ["reason", "choice"],
}
PICK_PROMPT = llm_client.prompt("link_picker")

_ANCHORS_JS = ("els => els.map(e => ({text: (e.innerText || e.getAttribute('aria-label') || '').trim(),"
               " href: e.href}))")


# ---------- safety filters ----------

def _safe(url):
    """http(s) only, and never localhost or private network addresses."""
    try:
        p = urlparse(url)
    except ValueError:
        return False
    if p.scheme not in ("http", "https") or not p.hostname:
        return False
    host = p.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".localhost", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)


def _is_junk(url, text=""):
    """Unsubscribe/privacy/social links. Never opened, because some GET links change state."""
    host = (urlparse(url).hostname or "").lower()
    if any(host == d or host.endswith("." + d) for d in JUNK_HOSTS):
        return True
    return bool(JUNK_RE.search(url) or JUNK_RE.search(text))


def _usable(snap):
    return _safe(snap["url"]) and not LOGIN_RE.search(urlparse(snap["url"]).path)


# ---------- browser (one shared instance for the whole run) ----------

_pw = _ctx = None


def _filter(route):
    if route.request.resource_type in BLOCKED:
        route.abort()
    else:
        route.continue_()


def _context():
    global _pw, _ctx
    if _ctx is None:
        from playwright.sync_api import sync_playwright
        _pw = sync_playwright().start()
        kw = {"user_agent": USER_AGENT} if USER_AGENT else {}
        _ctx = _pw.chromium.launch_persistent_context(
            PROFILE_DIR, headless=HEADLESS, accept_downloads=False, **kw)
        _ctx.set_default_timeout(TIMEOUT_MS)
        _ctx.route("**/*", _filter)       # skip images/media/fonts: faster, same text
        atexit.register(close)
    return _ctx


def close():
    global _pw, _ctx
    for thing, method in ((_ctx, "close"), (_pw, "stop")):
        try:
            if thing:
                getattr(thing, method)()
        except Exception:
            pass
    _pw = _ctx = None


# ---------- reading a page ----------

def _clean_links(anchors, page_url=""):
    """Keep safe, non-junk, unique http(s) links; apply-style links first; capped."""
    seen, out = {page_url}, []
    for a in anchors:
        href = (a.get("href") or "").strip()
        text = " ".join((a.get("text") or "").split())
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        if _is_junk(href, text) or not _safe(href):
            continue
        seen.add(href)
        out.append({"url": href, "text": text[:CAND_TEXT]})
    out.sort(key=lambda l: not APPLY_RE.search(l["text"]))   # stable: apply links first
    return out[:MAX_PAGE_LINKS]


def _snapshot(page):
    try:
        text = page.inner_text("body")
    except Exception:
        text = ""
    try:
        anchors = page.eval_on_selector_all("a[href]", _ANCHORS_JS)
    except Exception:
        anchors = []
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return {"url": page.url, "title": page.title(), "text": text[:PAGE_TEXT_CHARS],
            "links": _clean_links(anchors, page.url)}


def _open(ctx, url):
    page = ctx.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=IDLE_MS)   # some pages never go idle
        except Exception:
            pass
    except Exception:
        page.close()
        raise
    return page


def _follow(ctx, url, how):
    progress.note(f"resolver: {how} -> {url[:80]}")
    page = _open(ctx, url)
    try:
        return _snapshot(page)
    finally:
        page.close()


# ---------- finding the real posting on a thin page ----------

def _click_apply(ctx, page):
    """'Apply externally' buttons open a new tab instead of being links.
    Only buttons matching apply_button_regex are clicked, never a plain 'Apply'
    (on some sites that starts an in-site application)."""
    if not CLICK_BUTTONS:
        return None
    try:
        btn = page.get_by_role("button", name=BUTTON_RE).first
        if not btn.count():
            return None
        with ctx.expect_page(timeout=POPUP_MS) as info:
            btn.click(timeout=POPUP_MS)
        new = info.value
        try:
            new.wait_for_load_state("domcontentloaded", timeout=TIMEOUT_MS)
            snap = _snapshot(new)
        finally:
            new.close()
        progress.note(f"resolver: apply button -> {snap['url'][:80]}")
        return snap
    except Exception:
        return None


def build_message(hint, title, text, links):
    """The user message for a link pick. The trainer formats its examples with this too."""
    listing = "\n".join(f"[{i}] {l['url'][:LLM_LINK_CHARS]}  (text: {l['text']})"
                        for i, l in enumerate(links))
    return (f"Job: {hint}\nPage title: {title}\n\n"
            f"Page text:\n{text[:LLM_BODY_CHARS]}\n\nLinks:\n{listing}")


def _llm_pick(snap, cands, hint):
    """Small model picks the best link. ModelUnavailable propagates on purpose."""
    messages = [
        {"role": "system", "content": PICK_PROMPT},
        {"role": "user", "content": build_message(hint, snap["title"], snap["text"], cands)},
    ]
    llm_client.raw_input = {"hint": hint, "title": snap["title"], "text": snap["text"], "links": cands}
    with progress.stage("pick link (AI)"):
        raw = llm_client.chat(MODEL, messages, PICK_SCHEMA)
    try:
        idx = llm_client.parse_json(raw)["choice"]
    except (ValueError, KeyError, TypeError):
        return None
    return cands[idx]["url"] if isinstance(idx, int) and 0 <= idx < len(cands) else None

def _find_next(ctx, page, snap, hint):
    apply_links = [l for l in snap["links"] if APPLY_RE.search(l["text"])]
    if len(apply_links) == 1:
        return _follow(ctx, apply_links[0]["url"], "apply link")
    popup = _click_apply(ctx, page)
    if popup:
        return popup
    cands = (apply_links or snap["links"])[:MAX_CANDIDATES]
    if cands:
        url = _llm_pick(snap, cands, hint)
        if url:
            return _follow(ctx, url, "model pick")
    return None


# ---------- public ----------

def resolve(url, hint=""):
    """Open `url` and return {"url", "title", "text", "links"} for the posting page,
    or None if the link is unsafe, junk, a login wall, or can't be opened."""
    if not url or not _safe(url) or _is_junk(url):
        progress.note(f"resolver: skipped unsafe or junk link {(url or '')[:70]}")
        return None
    time.sleep(PAGE_DELAY)   # be polite to the sites we visit
    try:
        ctx = _context()
        page = _open(ctx, url)
        try:
            snap = _snapshot(page)
            if not _usable(snap):
                progress.note(f"resolver: login wall or unsafe landing page ({snap['url'][:70]}). "
                              "For Handshake, run: python -m poller.linkresolver --login")
                return None
            if len(snap["text"]) >= MIN_PAGE_CHARS:
                progress.note(f"resolver: landed on {snap['url'][:80]}")
                return snap
            progress.note(f"resolver: thin page ({len(snap['text'])} chars), looking for the posting link")
            nxt = _find_next(ctx, page, snap, hint)
            return nxt if nxt and _usable(nxt) else snap
        finally:
            page.close()
    except llm_client.ModelUnavailable:
        raise
    except Exception as e:
        progress.note(f"resolver: failed ({type(e).__name__}: {str(e)[:100]})")
        if re.search(r"closed|crash|disconnected", str(e), re.I):
            close()   # browser died; relaunch on the next link
        return None


def _login():
    from playwright.sync_api import sync_playwright
    close()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE_DIR, headless=False)
        page = ctx.new_page()
        page.goto(LOGIN_URL)
        input("Sign in in the browser window, then press Enter here to save the session...")
        ctx.close()
    print(f"Session saved in {PROFILE_DIR} (treat that folder as private).")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--login":
        _login()
    elif len(sys.argv) > 1:
        try:
            snap = resolve(sys.argv[1], " ".join(sys.argv[2:]))
        finally:
            close()
        if not snap:
            print("No page returned.")
            return
        print(f"url:   {snap['url']}\ntitle: {snap['title']}\ntext:  {len(snap['text'])} chars")
        print(snap["text"][:500].replace("\n", " "), "\n")
        for i, l in enumerate(snap["links"][:10]):
            print(f"[{i}] {l['url'][:90]}  ({l['text'][:40]})")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()