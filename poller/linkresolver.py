"""Link resolver: opens a link in a real browser and returns the page it leads to, plus ranked
ways to get to the real job posting if this page is not it.

It has no site-specific rules. For every page it:
  1. reads the whole page (nav/header/footer/sidebars hidden) and crops to the job title,
  2. checks for bot walls and login walls,
  3. clicks safe expanders ("show more") so truncated descriptions open,
  4. ranks every link by meaning (embeddings) and lists the safe buttons ("Apply", "View job")
     that could lead on to the posting.
Whether the page really is a job description is decided by the extractor. Only when it says the
page is not, click_through() presses the best safe button and reads where it leads.

A button is clicked only if: the page is not a form, the button is not inside a form with fields,
its label is short and looks like "open" (apply / view job / show more), and the label has none of
the action words (submit, send, save, share, sign in, confirm, delete, quick apply...).

Usage (from sarasa/):
    python -m poller.linkresolver --login                       # one-time sign-in (needs WSLg)
    python -m poller.linkresolver [--show] <url> "Company Job Title"
    python -m poller.linkresolver --click [--show] <url> "Company Job Title"   # also press the best button
    python -m poller.linkresolver --check <url> "Company Job Title"   # visible + full diagnosis
"""
import atexit
import ipaddress
import json
import math
import re
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from poller import config, llm_client, progress

R = config.cfg["resolver"]
MODEL = R["model"]                                   # only used by the link-resolver trainer now
PROFILE_DIR = config.path("browser_profile")
HEADLESS = R["headless"]
TIMEOUT_MS = R["timeout_ms"]
IDLE_MS = min(R["networkidle_timeout_ms"], 4000)
PAGE_DELAY = R["page_delay_seconds"]
MIN_PAGE_CHARS = R["min_page_chars"]
PAGE_TEXT_CHARS = R["page_text_chars"]
MAX_PAGE_LINKS = R["max_page_links"]
CAND_TEXT = R["candidate_text_chars"]
LLM_LINK_CHARS = R["llm_link_chars"]
LLM_BODY_CHARS = R["llm_body_chars"]
LOGIN_URL = R["login_url"]
USER_AGENT = R["user_agent"]
BLOCKED = set(R["blocked_resource_types"])
LOGIN_RE = re.compile(R["login_url_regex"], re.I)
JUNK_HOSTS = tuple(R["junk_hosts"])
JUNK_RE = re.compile(R["junk_url_regex"], re.I)

# optional settings
MAX_EXPANDS = R.get("max_expands", 3)
SETTLE_MS = R.get("settle_ms", 4000)
FORM_FIELDS = R.get("form_fields", 4)                # this many visible fillable fields = a form page
CLICK_TRIES = R.get("click_tries", 2)                # buttons tried per page by click_through
EMBED_MODEL = config.cfg.get("ranker", {}).get("embed_model", "nomic-embed-text")

COOKIE_FILE = Path(PROFILE_DIR) / "session_cookies.json"   # Chromium drops session cookies on close
STOP = {"the", "and", "for", "with", "inc", "llc", "ltd", "corp", "company", "job", "position"}

PICK_SCHEMA = {                                       # kept so the link_resolver trainer still imports
    "type": "object",
    "properties": {"reason": {"type": "string"}, "choice": {"type": "integer"}},
    "required": ["reason", "choice"],
}
PICK_PROMPT = llm_client.prompt("link_picker")

# What we want to reach, and what we never want. Score = similarity(want) - 0.8 * similarity(avoid).
WANT = ["view the full job description", "job posting details", "read more about this job",
        "see the complete job listing", "view job", "apply on the company website",
        "apply externally on the employer site"]
AVOID = ["sign in or log in", "create an account", "save this job for later", "share on social media",
         "privacy policy, terms and cookies", "unsubscribe from emails", "search all jobs",
         "company home page", "about us and benefits", "contact us", "download the app",
         "submit my application"]

# Labels that are never clicked and never followed: they change state or submit something.
HARD_NO_RE = re.compile(
    r"\b(submit|send|save|saved|bookmark|confirm|delete|remove|cancel|unsubscribe|subscribe|sign|"
    r"log\s?out|log\s?in|share|report|follow|accept|agree|decline|reject|withdraw|buy|pay|purchase|"
    r"checkout|register|join|donate|like|dismiss|hide|block|quick\s+apply|easy\s+apply|"
    r"one[- ]?click|1[- ]?click|apply\s+with|autofill|use\s+my|create\s+account)\b", re.I)
# Labels that open the posting: applying/viewing the job, or showing more of it.
OPEN_RE = re.compile(
    r"^\s*(apply(\s+(now|here|externally|online|today|on\s+.{1,30}|to\s+this\s+(job|role|position)|"
    r"for\s+this\s+(job|role|position)|manually))?|"
    r"(view|see|open|read)\s+(the\s+)?(full\s+)?(job|posting|listing|role|position|details?|description)"
    r"(\s+(details?|description|posting))?|learn\s+more\s+about\s+this\s+(job|role|position))\s*[.>»→]*\s*$", re.I)
EXPAND_RE = re.compile(r"\b(show|read|see|view)\s+(more|full|all|details|description)\b|"
                       r"full (job )?description|more details|\bexpand\b", re.I)
BOT_RE = re.compile(r"security verification|verify(ing)? you are (a )?human|just a moment|"
                    r"checking your browser|captcha|are you a robot|unusual traffic|access denied", re.I)

SKIP_SELECTOR = ("nav, header, footer, aside, [role=navigation], [role=banner], "
                 "[role=contentinfo], [role=complementary]")

_TEXT_JS = r"""() => {
  const hide = [...document.querySelectorAll('%s')];
  const old = hide.map(n => n.style.display);
  hide.forEach(n => n.style.display = 'none');
  const t = document.body.innerText;
  hide.forEach((n, i) => n.style.display = old[i]);
  return t;
}""" % SKIP_SELECTOR

_COLLECT_JS = r"""() => {
  const SKIP = '%s';
  const FIELD = 'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=image])' +
    ':not([type=checkbox]):not([type=radio]):not([type=search]), textarea, select';
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && (r.width || r.height); };
  const fields = [...document.querySelectorAll(FIELD)].filter(vis).length;
  const out = []; let n = 0;
  const sel = 'a[href], button, [role=button], [role=link], input[type=submit], input[type=button]';
  for (const e of document.querySelectorAll(sel)) {
    if (!vis(e)) continue;
    const text = (e.innerText || e.getAttribute('aria-label') || e.title || e.value || '')
      .trim().replace(/\s+/g, ' ');
    if (!text) continue;
    e.setAttribute('data-sid', String(n));
    const zone = e.closest(SKIP), form = e.closest('form');
    out.push({sid: n++, tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || '').toLowerCase(),
      text: text.slice(0, 120), href: e.tagName === 'A' ? e.href : '',
      inForm: !!form && [...form.querySelectorAll(FIELD)].filter(vis).length >= 2,
      zone: zone ? zone.tagName.toLowerCase() : '',
      cls: String(e.className && e.className.toString ? e.className : '').slice(0, 80)});
    if (n >= 400) break;
  }
  return {fields: fields, items: out};
}""" % SKIP_SELECTOR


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


def _words(s):
    return set(re.findall(r"[a-z0-9]{3,}", (s or "").lower()))


def _nofrag(url):
    return url.split("#")[0]


def _click_kind(e, snap):
    """(kind, why). kind is 'expand' (show more), 'open' (apply / view job) or '' (never click)."""
    t = e["text"]
    if e["tag"] == "input" and e.get("type") in ("submit", "image"):
        return "", "submit input"
    if snap["fields"] >= FORM_FIELDS:
        return "", "this page is a form"
    if e["inForm"]:
        return "", "inside a form with fields"
    if len(t) > 40:
        return "", "label too long"
    m = HARD_NO_RE.search(t)
    if m:
        return "", f"action word '{m.group(0)}'"
    if re.search(r"submit", e.get("cls", ""), re.I):
        return "", "styled as a submit button"
    if e["href"] and _nofrag(e["href"]) != _nofrag(snap["url"]) and not e["href"].startswith("javascript"):
        return "", "it is a link (handled by link ranking)"
    if EXPAND_RE.search(t):
        return "expand", ""
    if OPEN_RE.search(t):
        return "open", ""
    return "", "label does not open a posting"


# ---------- embeddings (Ollama) ----------

_vec = {}


def _ollama_host():
    m = config.cfg.get("model", {})
    for k in ("host", "base_url", "url", "address", "ollama_host"):
        if m.get(k):
            return str(m[k]).rstrip("/")
    return "http://localhost:11434"


def _embed(texts):
    if len(_vec) > 5000:
        _vec.clear()
    need = [t for t in dict.fromkeys(texts) if t not in _vec]
    if need:
        body = json.dumps({"model": EMBED_MODEL, "input": ["clustering: " + t for t in need]}).encode()
        req = urllib.request.Request(_ollama_host() + "/api/embed", body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            vecs = json.loads(r.read())["embeddings"]
        for t, v in zip(need, vecs):
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            _vec[t] = [x / n for x in v]
    return [_vec[t] for t in texts]


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _label(it):
    p = urlparse(it.get("url") or "")
    path = re.sub(r"[^a-z0-9]+", " ", ((p.hostname or "") + " " + p.path).lower()).strip()[:80]
    return f"{it['text'][:CAND_TEXT]} | {path}"


def _score_embed(items):
    vecs = _embed([_label(i) for i in items] + WANT + AVOID)
    n, k = len(items), len(WANT)
    want, avoid = vecs[n:n + k], vecs[n + k:]
    for it, v in zip(items, vecs[:n]):
        it["score"] = max(_dot(v, w) for w in want) - 0.8 * max(_dot(v, a) for a in avoid)


_GOOD = re.compile(r"\b(view|details?|description|read more|full|posting|listing|job|apply)\b", re.I)


def _score_keywords(items):
    """Fallback when the embedding model is unavailable."""
    for it in items:
        it["score"] = 0.3 * bool(_GOOD.search(it["text"])) - 0.3 * bool(HARD_NO_RE.search(it["text"]))


def _score(items):
    try:
        _score_embed(items)
    except Exception as e:
        progress.note(f"resolver: embeddings unavailable ({type(e).__name__}), using keyword ranking")
        _score_keywords(items)


def rank_links(links, hint=""):
    """links: [{"url", "text", optional "zone"}] -> the safe ones, best first, with a 'score'.
    Links with action labels (save, share, sign in, submit...) are dropped; footer and nav links
    are pushed down. Used on emails and on pages."""
    items, seen = [], set()
    for l in links:
        url = (l.get("url") or "").strip()
        text = " ".join((l.get("text") or "").split())
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        if not _safe(url) or _is_junk(url, text) or HARD_NO_RE.search(text):
            continue
        seen.add(url)
        items.append({"url": url, "text": text[:CAND_TEXT], "zone": l.get("zone", "")})
    if not items:
        return []
    _score(items)
    want = _words(hint) - STOP
    for it in items:
        if want:
            seen_words = _words(it["text"] + " " + (urlparse(it["url"]).path or ""))
            it["score"] += 0.3 * len(want & seen_words) / len(want)
        if it["zone"]:
            it["score"] -= 0.08                      # nav / header / footer / sidebar
        it["score"] = round(it["score"], 4)
    items.sort(key=lambda i: -i["score"])
    return items[:MAX_PAGE_LINKS]


def _actions(snap):
    """Safe 'open' buttons on this page, best first."""
    if snap["fields"] >= FORM_FIELDS:
        return []
    items = []
    for e in snap["elements"]:
        kind, _ = _click_kind(e, snap)
        if kind == "open":
            items.append({"sid": e["sid"], "text": e["text"], "url": ""})
    if not items:
        return []
    _score(items)
    for it in items:
        if re.search(r"extern|company|employer|site", it["text"], re.I):
            it["score"] += 0.1                       # leaves the aggregator for the real posting
        it["score"] = round(it["score"], 4)
    items.sort(key=lambda i: -i["score"])
    return items


# ---------- browser (one shared instance for the whole run) ----------

_pw = _ctx = None


def _filter(route):
    if route.request.resource_type in BLOCKED:
        route.abort()
    else:
        route.continue_()


def _launch_kwargs(headless):
    """Same setup for login and resolving, so the saved session is accepted."""
    kw = {"headless": headless, "accept_downloads": False,
          "ignore_default_args": ["--enable-automation"],
          "args": ["--disable-blink-features=AutomationControlled"]}
    if headless:
        kw["channel"] = "chromium"                   # new headless mode, harder for bot checks to spot
    if USER_AGENT:
        kw["user_agent"] = USER_AGENT
    return kw


def _load_cookies(ctx):
    try:
        cookies = json.loads(COOKIE_FILE.read_text())
        if cookies:
            ctx.add_cookies(cookies)
    except (OSError, ValueError):
        pass
    except Exception as e:
        progress.note(f"resolver: could not restore saved cookies ({str(e)[:80]})")


def _context():
    global _pw, _ctx
    if _ctx is None:
        from playwright.sync_api import sync_playwright
        _pw = sync_playwright().start()
        kw = _launch_kwargs(HEADLESS)
        try:
            _ctx = _pw.chromium.launch_persistent_context(PROFILE_DIR, **kw)
        except Exception:
            kw.pop("channel", None)                  # older Playwright without channel="chromium"
            _ctx = _pw.chromium.launch_persistent_context(PROFILE_DIR, **kw)
        _ctx.set_default_timeout(TIMEOUT_MS)
        _load_cookies(_ctx)
        _ctx.route("**/*", _filter)                  # skip images/media/fonts: faster, same text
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

def _settle(page):
    """Wait until the visible text stops changing (single-page apps draw after 'load')."""
    last, same, waited = -1, 0, 0
    while waited < SETTLE_MS:
        try:
            n = page.evaluate("document.body ? document.body.innerText.length : 0")
        except Exception:
            n = 0
        same = same + 1 if n and n == last else 0
        if same >= 2:
            return
        last = n
        page.wait_for_timeout(300)
        waited += 300


def _open(ctx, url):
    page = ctx.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded")
        try:
            page.wait_for_load_state("networkidle", timeout=IDLE_MS)
        except Exception:
            pass
        _settle(page)
    except Exception:
        page.close()
        raise
    return page


def _focus(text, hint):
    """Start the text at the line that best matches the job title, so side lists of other
    jobs that come before it in the page do not crowd it out."""
    want = _words(hint) - STOP
    lines = text.split("\n")
    if not want or len(lines) < 6:
        return text
    best, at = 0.0, -1
    for i, l in enumerate(lines[:400]):
        if not l.strip() or len(l) > 200:
            continue
        s = len(want & _words(l)) / len(want)
        if s > best:
            best, at = s, i
    return "\n".join(lines[max(0, at - 2):]) if best >= 0.6 and at > 3 else text


def _snapshot(page, hint=""):
    try:
        text = page.evaluate(_TEXT_JS) or ""         # page text without nav/header/footer/sidebars
    except Exception:
        text = ""
    if len(text) < MIN_PAGE_CHARS:                   # a site that wraps everything in a landmark
        try:
            text = page.inner_text("body")
        except Exception:
            text = ""
    text = _focus(re.sub(r"\n\s*\n+", "\n\n", text).strip(), hint)
    try:
        res = page.evaluate(_COLLECT_JS)
        elements, fields = res["items"], res["fields"]
    except Exception:
        elements, fields = [], 0
    try:
        has_password = page.locator("input[type=password]:visible").count() > 0
    except Exception:
        has_password = False
    return {"url": page.url, "title": page.title(), "text": text[:PAGE_TEXT_CHARS],
            "elements": elements, "fields": fields, "has_password": has_password}


def _wall(snap):
    """Why this page is useless (bot check, login), or ''."""
    if not _safe(snap["url"]):
        return "unsafe landing page"
    if len(snap["text"]) < 1500 and BOT_RE.search(snap["title"] + " " + snap["text"][:600]):
        return 'bot check (try "headless": false in config.json)'
    if LOGIN_RE.search(urlparse(snap["url"]).path) or (snap["has_password"] and len(snap["text"]) < 2500):
        return "login page (run: python -m poller.linkresolver --login)"
    return ""


def _expand(page, snap):
    """Click safe 'show more' controls so truncated descriptions open. Returns True if it clicked."""
    clicked = 0
    for e in snap["elements"]:
        if clicked >= MAX_EXPANDS:
            break
        if _click_kind(e, snap)[0] != "expand":
            continue
        try:
            known, before = len(page.context.pages), page.url
            page.locator('[data-sid="%d"]' % e["sid"]).first.click(timeout=2000)
            page.wait_for_timeout(400)
            for extra in page.context.pages[known:]:
                extra.close()
            clicked += 1
            if page.url != before:
                break                                # it navigated: stop, the snapshot will show where
        except Exception:
            continue
    return clicked > 0


def _finish(snap, hint):
    """Turn a raw snapshot into what callers get."""
    here = _nofrag(snap["url"])
    cands = [{"url": e["href"], "text": e["text"], "zone": e["zone"]}
             for e in snap["elements"] if e["href"] and _nofrag(e["href"]) != here]
    return {"url": snap["url"], "title": snap["title"], "text": snap["text"],
            "links": rank_links(cands, hint),
            "actions": [a["text"] for a in _actions(snap)]}   # safe buttons; see click_through()


# ---------- public ----------

def resolve(url, hint=""):
    """Open `url`; return {"url", "title", "text", "links", "actions"}. links are ranked candidates
    for the real posting, best first; actions are labels of safe buttons click_through() could press.
    None if the link is unsafe/junk, a login or bot wall, or fails."""
    if not url or not _safe(url) or _is_junk(url):
        progress.note(f"resolver: skipped unsafe or junk link {(url or '')[:70]}")
        return None
    time.sleep(PAGE_DELAY)                           # be polite to the sites we visit
    try:
        ctx = _context()
        page = _open(ctx, url)
        try:
            snap = _snapshot(page, hint)
            why = _wall(snap)
            if why:
                progress.note(f"resolver: {why} at {snap['url'][:70]}")
                return None
            if _expand(page, snap):
                snap = _snapshot(page, hint)
            progress.note(f"resolver: read {snap['url'][:80]} ({len(snap['text'])} chars)")
            return _finish(snap, hint)
        finally:
            page.close()
    except llm_client.ModelUnavailable:
        raise
    except Exception as e:
        progress.note(f"resolver: failed ({type(e).__name__}: {str(e)[:100]})")
        if re.search(r"closed|crash|disconnected", str(e), re.I):
            close()                                  # browser died; relaunch on the next link
        return None


def _press(ctx, page, act, hint):
    """Click one already-vetted button; return the page it opens (new tab or same tab), or None."""
    known, start = set(ctx.pages), page.url
    progress.note(f"resolver: pressing {act['text']!r} (not a form, label allowed)")
    try:
        loc = page.locator('[data-sid="%d"]' % act["sid"]).first
        loc.scroll_into_view_if_needed(timeout=3000)
        loc.click(timeout=5000)
    except Exception as e:
        progress.note(f"resolver: could not press it ({type(e).__name__})")
        return None
    fresh, new = [], None
    for _ in range(30):                              # up to ~9 s for a new tab or a navigation
        page.wait_for_timeout(300)
        fresh = [p for p in ctx.pages if p not in known]
        if fresh:
            new = fresh[0]
            break
        if _nofrag(page.url) != _nofrag(start):
            new = page
            break
    if new is None:
        progress.note("resolver: nothing opened")
        return None
    try:
        new.wait_for_load_state("domcontentloaded", timeout=TIMEOUT_MS)
        try:
            new.wait_for_load_state("networkidle", timeout=IDLE_MS)
        except Exception:
            pass
        _settle(new)
        snap = _snapshot(new, hint)
    finally:
        for p in fresh:
            try:
                p.close()
            except Exception:
                pass
    why = _wall(snap)
    if why:
        progress.note(f"resolver: it led to a {why}")
        return None
    out = _finish(snap, hint)
    out["clicked"] = act["text"]
    progress.note(f"resolver: it led to {snap['url'][:80]} ({len(snap['text'])} chars)")
    return out


def click_through(url, hint=""):
    """Reopen `url` and press its best safe button ('Apply externally', 'View job'...), then read
    where that leads. Same shape as resolve(), plus "clicked". None if there is no safe button,
    the page is a form, or nothing opens. Call this only when the page is not the full posting."""
    if not url or not _safe(url) or _is_junk(url):
        return None
    time.sleep(PAGE_DELAY)
    try:
        ctx = _context()
        page = _open(ctx, url)
        try:
            snap = _snapshot(page, hint)
            if _wall(snap):
                return None
            acts = _actions(snap)
            if not acts:
                progress.note("resolver: no safe button to press on this page")
            for act in acts[:CLICK_TRIES]:
                out = _press(ctx, page, act, hint)
                if out:
                    return out
            return None
        finally:
            page.close()
    except llm_client.ModelUnavailable:
        raise
    except Exception as e:
        progress.note(f"resolver: click-through failed ({type(e).__name__}: {str(e)[:100]})")
        if re.search(r"closed|crash|disconnected", str(e), re.I):
            close()
        return None


def build_message(hint, title, text, links):
    """Kept for the link_resolver trainer, which formats its examples with this."""
    listing = "\n".join(f"[{i}] {l['url'][:LLM_LINK_CHARS]}  (text: {l['text']})"
                        for i, l in enumerate(links))
    return (f"Job: {hint}\nPage title: {title}\n\n"
            f"Page text:\n{text[:LLM_BODY_CHARS]}\n\nLinks:\n{listing}")


# ---------- login and diagnosis ----------

def _login():
    from playwright.sync_api import sync_playwright
    close()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFILE_DIR, **_launch_kwargs(False))
        page = ctx.new_page()
        page.goto(LOGIN_URL)
        input("Sign in in the browser window, wait until you see your home page,\n"
              "then press Enter here to save the session...")
        try:
            COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
            COOKIE_FILE.write_text(json.dumps(ctx.cookies()))
            COOKIE_FILE.chmod(0o600)
        except Exception as e:
            print(f"Could not save cookies: {e}")
        ctx.close()
    print(f"Session saved in {PROFILE_DIR} (treat that folder as private).")


def _check(url, hint=""):
    """Visible browser: show what the resolver reads, ranks, and would or would not click."""
    global HEADLESS
    HEADLESS = False
    close()
    try:
        page = _open(_context(), url)
        snap = _snapshot(page, hint)
        out = _finish(snap, hint)
        print(f"final url:     {snap['url']}")
        print(f"title:         {snap['title']}")
        print(f"text length:   {len(snap['text'])}   wall: {_wall(snap) or 'none'}")
        print(f"form page:     {snap['fields'] >= FORM_FIELDS}  ({snap['fields']} visible fillable fields)")
        print("\nTop links (score  zone  text -> url):")
        for l in out["links"][:12]:
            print(f"  {l['score']:+.3f}  {l['zone'] or '-':7} {l['text'][:40]!r} -> {l['url'][:70]}")
        print("\nSafe buttons, best first (these are what click_through would press):")
        for a in _actions(snap)[:6]:
            print(f"  {a['score']:+.3f}  {a['text']!r}")
        print("\nButtons and links with 'apply/more/view/show' in the label, and the decision:")
        for e in snap["elements"]:
            if re.search(r"apply|more|view|show|expand", e["text"], re.I):
                kind, why = _click_kind(e, snap)
                print(f"  {e['text'][:40]!r:44} {('will click (' + kind + ')') if kind else 'will NOT click: ' + why}")
        print("\nfirst 600 characters of text:\n" + snap["text"][:600])
        page.close()
    finally:
        close()


def main():
    global HEADLESS
    args = sys.argv[1:]
    if "--show" in args:
        HEADLESS = False
        args.remove("--show")
    click = "--click" in args
    if click:
        args.remove("--click")
    if args and args[0] == "--login":
        _login()
    elif args and args[0] == "--check" and len(args) > 1:
        _check(args[1], " ".join(args[2:]))
    elif args:
        hint = " ".join(args[1:])
        try:
            page = click_through(args[0], hint) if click else resolve(args[0], hint)
        finally:
            close()
        if not page:
            print("No page returned.")
            return
        print(f"url:   {page['url']}\ntitle: {page['title']}\ntext:  {len(page['text'])} chars")
        if page.get("clicked"):
            print(f"pressed: {page['clicked']!r}")
        print(page["text"][:500].replace("\n", " "), "\n")
        print("safe buttons:", page.get("actions") or "none")
        for i, l in enumerate(page["links"][:10]):
            print(f"[{i}] {l['score']:+.3f} {l['url'][:80]}  ({l['text'][:40]})")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()