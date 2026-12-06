"""Browser agent that finds internship postings the way a person would.

Look at the page, decide what kind it is (home, career page, listing, job description, login,
create-account, application), rank the links and buttons by text embeddings, open the most
likely one, and look again. At a listing it searches "intern" and "co-op" and pages through.

companies.json needs only: name, source "browser", start (any page of the company's site).
Logins and what it learns are kept in systemdata/ (see vault.py).
"""
import getpass
import re
import sys
from urllib.parse import urlparse

from . import embed, vault

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
MAX_DEPTH = 4
MAX_STEPS = 40
BREADTH = 4
MAX_PAGES = 8
TERMS = ["intern", "co-op"]

SCAN_JS = r"""
() => {
  const vis = (e) => {
    const r = e.getBoundingClientRect();
    const s = getComputedStyle(e);
    return r.width > 2 && r.height > 2 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const region = (e) => {
    if (e.closest('footer,[role=contentinfo]')) return 'footer';
    if (e.closest('nav,[role=navigation]')) return 'nav';
    if (e.closest('header,[role=banner]')) return 'header';
    if (e.closest('main,[role=main]')) return 'main';
    return 'body';
  };
  document.querySelectorAll('[data-scan-id]').forEach((e) => e.removeAttribute('data-scan-id'));
  let n = 0;
  const els = [];
  const sel = 'a[href], button, [role=button], [role=link], [role=tab], [role=menuitem], input[type=submit], input[type=button], summary';
  for (const e of document.querySelectorAll(sel)) {
    if (els.length >= 500) break;
    if (e.disabled || e.getAttribute('aria-disabled') === 'true' || !vis(e)) continue;
    const full = (e.innerText || e.value || '').trim();
    const text = (full || e.getAttribute('aria-label') || e.title || '').replace(/\s+/g, ' ').slice(0, 160);
    const href = typeof e.href === 'string' ? e.href : '';
    if (!text && !href) continue;
    const id = n++;
    e.setAttribute('data-scan-id', String(id));
    els.push({id, tag: e.tagName.toLowerCase(), text, full: full.slice(0, 400), href, region: region(e)});
  }
  const inputs = [];
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const t = (e.type || e.tagName).toLowerCase();
    if (t === 'hidden' || t === 'submit' || t === 'button') continue;
    if (!vis(e) && t !== 'checkbox' && t !== 'radio' && t !== 'file') continue;
    const id = n++;
    e.setAttribute('data-scan-id', String(id));
    const lab = e.labels && e.labels[0] ? e.labels[0].innerText : '';
    inputs.push({id, type: t, name: e.name || '', ph: e.placeholder || '',
      aria: e.getAttribute('aria-label') || '', label: (lab || '').trim().slice(0, 100),
      auto: e.getAttribute('data-automation-id') || '', ac: e.autocomplete || '', value: e.value || ''});
  }
  const h1 = document.querySelector('h1');
  return {url: location.href, title: document.title, h1: h1 ? h1.innerText.trim() : '',
          text: (document.body ? document.body.innerText : '').slice(0, 30000), els, inputs};
}
"""

MAIN_JS = r"""
() => {
  const m = document.querySelector('main, [role=main], article');
  const t = m ? m.innerText : '';
  return (t.length > 400 ? t : (document.body ? document.body.innerText : '')).slice(0, 30000);
}
"""

JD_WORDS = ("responsibilities", "qualifications", "requirements", "what you'll do", "what you will do",
            "about the role", "about the job", "job description", "preferred qualifications",
            "minimum qualifications", "basic qualifications", "who you are", "what we offer",
            "equal opportunity", "apply now")
JOB_HREF = re.compile(r"/(jobs?|positions?|openings?|requisitions?|vacanc[a-z]*|job-?details?|jobdetail)/[^/?#]+"
                      r"|[?&](job_?id|req_?id|requisition_?id|jid)=|/\d{6,}", re.I)
JOB_NOT = re.compile(r"/(search|alerts?|saved|login|signin|talent|categories|locations?|teams?|faq|students?|"
                     r"early-?careers?|life|culture)(/|$)", re.I)
GENERIC = re.compile(r"^(apply|apply now|view|view job|learn more|read more|details|see more|more|save)$", re.I)
BLOCK = re.compile(r"verify you are (a )?human|captcha|access denied|unusual traffic|are you a robot|"
                   r"request blocked|checking your browser", re.I)
JOBS_PAGE = re.compile(r"search jobs|job search|find (a )?jobs?|search results|jobs found|results found|"
                       r"open positions|search-jobs|/jobs|/careers", re.I)
SEARCH_HINT = re.compile(r"search|keyword|job title|find a job|what are you looking", re.I)
NOT_SEARCH = re.compile(r"location|city|zip|email|postal|password", re.I)
AUTH = re.compile(r"\b(sign[ -]?in|log[ -]?in|login|my account|account|sign[ -]?up|register|"
                  r"create (an )?account|join now)\b", re.I)
CREATE_LINK = re.compile(r"create (an )?account|sign[ -]?up|register|new user|join now", re.I)
LOGIN_LINK = re.compile(r"sign[ -]?in|log[ -]?in|already have an account", re.I)
BAD_LABEL = re.compile(r"privacy|cookie|terms|legal|accessib|sitemap|facebook|twitter|instagram|linkedin|"
                       r"youtube|tiktok|investor|newsroom|press|contact us|subscribe|newsletter|donate|"
                       r"\bshop\b|\bstore\b|\bcart\b|language|español|country|region", re.I)
BAD_HREF = re.compile(r"^(mailto|tel|javascript):|\.(pdf|jpe?g|png|gif|zip|docx?)(\?|$)|facebook\.com|twitter\.com|"
                      r"//x\.com|instagram\.com|linkedin\.com/(company|in|share)|youtube\.com|tiktok\.com|"
                      r"apps\.apple\.com|play\.google\.com", re.I)
COOKIE_BTN = re.compile(r"^\s*(accept( all)?( cookies)?|allow all( cookies)?|agree|i agree|got it|ok|okay|"
                        r"accept (&|and) continue)\s*$", re.I)
NEXT = re.compile(r"^(next( page)?|load more|show more|view more|more jobs|see more|›|»|>)$", re.I)
SUBMIT_LOGIN = re.compile(r"^(sign[ -]?in|log[ -]?in|login|continue|next|submit|verify)\b", re.I)
SUBMIT_CREATE = re.compile(r"^(create( an)? account|sign[ -]?up|register|continue|next|submit|join)\b", re.I)
NOT_SUBMIT = re.compile(r"google|apple|facebook|microsoft|linkedin|github|\bwith\b|\bsso\b", re.I)
AGREE = re.compile(r"agree|terms|privacy|consent|acknowledge|accept|read and", re.I)
NOT_AGREE = re.compile(r"news|market|offer|promo|update|sms|text me|email me", re.I)

GOAL_TEXT = {
    "careers": "careers, jobs, work with us, join our team, open positions, search jobs",
    "internships": "internships and co-ops, students and early careers, university recruiting, "
                   "search all jobs, view open positions",
}
KEYS = {
    "careers": re.compile(r"career|\bjobs?\b|join (us|our)|work (with|at|for) us|opportunit|employment|"
                          r"open positions|talent", re.I),
    "internships": re.compile(r"intern|co-?op|student|early[- ]career|graduate|campus|universit|entry[- ]level|"
                              r"search (all )?jobs|job search|view (all |open )?(jobs|positions|openings)|"
                              r"open positions|all jobs|find (a )?job|explore (jobs|roles)|openings", re.I),
}


# ---------------------------------------------------------------- page understanding

def norm(url):
    return url.split("#")[0].rstrip("/").lower()


def job_links(scan):
    out, seen = [], set()
    for e in scan["els"]:
        href = e["href"]
        if e["tag"] != "a" or not href.startswith("http") or href in seen:
            continue
        u = urlparse(href)
        target = u.path + ("?" + u.query if u.query else "")
        if not JOB_HREF.search(target) or JOB_NOT.search(u.path):
            continue
        lines = [ln.strip() for ln in (e["full"] or e["text"]).splitlines() if ln.strip()]
        title = next((ln for ln in lines if len(ln) >= 4 and not GENERIC.match(ln)), "")
        if not title:
            continue
        seen.add(href)
        rest = lines[lines.index(title) + 1:]
        out.append({"link": href, "title": title, "location": next((ln for ln in rest if len(ln) < 80), "")})
    return out


def find_search_box(scan):
    for i in scan["inputs"]:
        if i["type"] not in ("search", "text"):
            continue
        blob = " ".join([i["name"], i["ph"], i["aria"], i["label"], i["auto"]])
        if (i["type"] == "search" or SEARCH_HINT.search(blob)) and not NOT_SEARCH.search(blob):
            return i
    return None


def find_next(scan):
    for e in scan["els"]:
        if NEXT.match(e["text"]) or re.search(r"\bnext\b", e["text"], re.I) and len(e["text"]) < 25:
            return e
    return None


def classify(scan):
    """One of: blocked, login, create, application, jd, listing, career_home, home."""
    low = scan["text"].lower()
    head = low[:2500]
    url = scan["url"].lower()
    ins = scan["inputs"]
    if len(low) < 2500 and BLOCK.search(head):
        return "blocked"
    pws = [i for i in ins if i["type"] == "password"]
    if pws:
        return "create" if len(pws) >= 2 else "login"
    jobs = job_links(scan)
    if (len(low) < 1800 and not jobs and re.search(r"sign in|log in|login", head)
            and any(i["type"] in ("email", "text") for i in ins)):
        return "login"
    if any(i["type"] == "file" for i in ins) and len(ins) >= 3:
        return "application"
    if re.search(r"/apply\b|/application", url) and len(ins) >= 4:
        return "application"
    if sum(w in low for w in JD_WORDS) >= 3 and len(low) > 1500 and len(jobs) < 5:
        return "jd"
    if len(jobs) >= 3:
        return "listing"
    if find_search_box(scan) and JOBS_PAGE.search(url + " " + head):
        return "listing"
    if re.search(r"career|jobs|join-us|work-with-us", url):
        return "career_home"
    return "home"


# ---------------------------------------------------------------- browser plumbing

_S = {"pw": None, "browser": None, "show": False, "ctxs": {}}


def configure(show=False):
    _S["show"] = show


def _browser():
    if _S["browser"] is None:
        from playwright.sync_api import sync_playwright
        _S["pw"] = sync_playwright().start()
        _S["browser"] = _S["pw"].chromium.launch(headless=not _S["show"])
    return _S["browser"]


def _context(name):
    if name not in _S["ctxs"]:
        kw = {"user_agent": UA, "viewport": {"width": 1366, "height": 900}, "locale": "en-US"}
        sp = vault.session_path(name)
        try:
            ctx = _browser().new_context(**kw, **({"storage_state": str(sp)} if sp.exists() else {}))
        except Exception:
            ctx = _browser().new_context(**kw)
        ctx.set_default_timeout(15000)
        _S["ctxs"][name] = ctx
    return _S["ctxs"][name]


def shutdown():
    for ctx in _S["ctxs"].values():
        try:
            ctx.close()
        except Exception:
            pass
    _S["ctxs"].clear()
    for key, closer in (("browser", "close"), ("pw", "stop")):
        try:
            if _S[key]:
                getattr(_S[key], closer)()
        except Exception:
            pass
        _S[key] = None


def list_postings(company, title_ok):
    if not company.get("start"):
        print(f"{company['name']}: add a 'start' URL in companies.json")
        return
    agent = Agent(company, title_ok)
    for p in agent.run():
        yield p


# ---------------------------------------------------------------- the agent

class Agent:
    def __init__(self, company, title_ok):
        self.company = company
        self.name = company["name"]
        self.title_ok = title_ok
        self.show = _S["show"]
        self.ctx = _context(self.name)
        self.main = self.ctx.new_page()
        self.main.on("dialog", lambda d: d.dismiss())
        self.page = self.main
        self.extra = []
        self.tried = set()
        self.visited = set()
        self.auth_tries = {}
        self.allow_auth = False
        self.blocked = False
        self.steps = 0

    # ---- helpers
    def say(self, msg):
        print(f"  [{self.name}] {msg}", flush=True)

    def settle(self, page=None):
        page = page or self.page
        try:
            page.wait_for_load_state("domcontentloaded", timeout=15000)
        except Exception:
            pass
        try:
            page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        try:
            page.wait_for_timeout(800)
        except Exception:
            pass

    def scan(self):
        for _ in range(3):
            try:
                return self.page.evaluate(SCAN_JS)
            except Exception:
                self.settle()
        return {"url": self.page.url, "title": "", "h1": "", "text": "", "els": [], "inputs": []}

    def scroll(self):
        try:
            self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            self.page.wait_for_timeout(700)
            self.page.evaluate("window.scrollTo(0, 0)")
        except Exception:
            pass

    def dismiss_banners(self):
        try:
            btn = self.page.locator("button:visible, [role=button]:visible").filter(has_text=COOKIE_BTN).first
            if btn.count():
                btn.click(timeout=1500)
        except Exception:
            pass

    def goto(self, url):
        for p in self.extra:
            try:
                p.close()
            except Exception:
                pass
        self.extra = []
        self.page = self.main
        try:
            self.page.goto(url, timeout=45000, wait_until="domcontentloaded")
        except Exception as e:
            self.say(f"could not open {url[:80]} ({str(e)[:60]})")
            return False
        self.settle()
        self.visited.add(norm(self.page.url))
        return True

    def follow(self, c):
        href = c.get("href", "")
        before = set(self.ctx.pages)
        loc = self.page.locator(f'[data-scan-id="{c["id"]}"]').first
        try:
            if (c["tag"] == "a" and href.startswith("http")
                    and norm(href) != norm(self.page.url) and not href.endswith("#")):
                self.page.goto(href, timeout=45000, wait_until="domcontentloaded")
            else:
                loc.scroll_into_view_if_needed(timeout=3000)
                loc.click(timeout=5000)
        except Exception:
            try:
                loc.click(timeout=3000, force=True)
            except Exception:
                return False
        self.settle()
        fresh = [p for p in self.ctx.pages if p not in before]
        if fresh:
            self.extra.extend(fresh)
            self.page = fresh[-1]
            self.settle()
        self.visited.add(norm(self.page.url))
        return True

    def save_session(self):
        try:
            self.ctx.storage_state(path=str(vault.session_path(self.name)))
        except Exception:
            pass

    # ---- main loop
    def run(self):
        starts = []
        remembered = vault.recall(self.name).get("listing_url")
        if remembered:
            starts.append(remembered)
        starts.append(self.company["start"])
        for allow in (False, True):
            self.allow_auth = allow
            for url in starts:
                self.tried.clear()
                self.visited.clear()
                self.steps = 0
                if not self.goto(url):
                    continue
                res = self.explore(0)
                if res is not None:
                    self.save_session()
                    return res
                if self.blocked:
                    self.say("site is showing a bot check; skipping")
                    return []
            if self.blocked:
                break
        self.say("could not find a job listing")
        return []

    def explore(self, depth):
        if self.steps >= MAX_STEPS:
            return None
        self.steps += 1
        self.dismiss_banners()
        self.scroll()
        scan = self.scan()
        kind = classify(scan)
        self.say(f"{'  ' * depth}{kind}: {scan['url'][:90]}")
        if kind == "blocked":
            self.blocked = True
            return None
        if kind in ("login", "create"):
            if self.handle_auth(scan, kind):
                return self.explore(depth)
            return None
        if kind == "listing":
            return self.collect()
        if kind == "jd":
            return self.single_jd(scan)
        if kind == "application" or depth >= MAX_DEPTH:
            return None
        goal = "internships" if kind == "career_home" else "careers"
        here = self.page.url
        for c in self.rank(scan, goal):
            key = (norm(here), c["key"])
            if key in self.tried:
                continue
            self.tried.add(key)
            self.say(f"{'  ' * depth}-> {c['text'][:50] or c['href'][:50]}")
            if not self.follow(c):
                continue
            res = self.explore(depth + 1)
            if res is not None:
                return res
            if self.blocked:
                return None
            self.goto(here)
        return None

    def rank(self, scan, goal):
        here = self.page.url
        seen, cands = set(), []
        for e in scan["els"]:
            label, href = e["text"], e["href"]
            if not label or BAD_HREF.search(href) or BAD_LABEL.search(label):
                continue
            auth = bool(AUTH.search(label))
            if auth and not self.allow_auth:
                continue
            if href and (norm(href) == norm(here) or norm(href) in self.visited):
                continue
            key = href or label
            if key in seen:
                continue
            seen.add(key)
            c = dict(e)
            c["key"], c["auth"] = key, auth
            cands.append(c)
        if not cands:
            return []
        texts = [f"{c['text']} {re.sub(r'[/_-]+', ' ', urlparse(c['href']).path)[:80]}".strip() for c in cands]
        sims = embed.similarities(GOAL_TEXT[goal], texts)
        have = embed.available()
        scored = []
        for c, t, sim in zip(cands, texts, sims):
            kw = bool(KEYS[goal].search(t))
            s = (sim if have else 0.0) + (0.25 if kw else 0.0)
            if c["region"] in ("nav", "header"):
                s += 0.04
            if c["region"] == "footer" and goal == "careers":
                s += 0.04
            if len(c["text"]) > 80:
                s -= 0.15
            if c["auth"]:
                s += 0.6
            elif not have and not kw:
                continue
            scored.append((s, c))
        scored.sort(key=lambda x: -x[0])
        return [c for _, c in scored[:BREADTH]]

    # ---- reading listings
    def collect(self):
        base = self.page.url
        found = {}
        for i, term in enumerate(TERMS):
            if i:
                self.goto(base)
            box = find_search_box(self.scan())
            if box:
                self.search(box, term)
            found.update(self.harvest())
            if not box:
                break
        jobs = [j for j in found.values() if self.title_ok(j["title"])]
        vault.remember(self.name, listing_url=base)
        self.say(f"{len(found)} listings read, {len(jobs)} match internship/co-op")
        return [{"company": self.name, "title": j["title"], "link": j["link"],
                 "location": j["location"], "fetch": self.fetcher(j["link"])} for j in jobs]

    def search(self, box, term):
        try:
            loc = self.page.locator(f'[data-scan-id="{box["id"]}"]').first
            loc.click(timeout=3000)
            loc.fill(term)
            loc.press("Enter")
            self.settle()
            self.page.wait_for_timeout(1500)
        except Exception as e:
            self.say(f"search failed ({str(e)[:60]})")

    def harvest(self):
        found = {}
        for _ in range(MAX_PAGES):
            self.scroll()
            scan = self.scan()
            fresh = 0
            for j in job_links(scan):
                if j["link"] not in found:
                    found[j["link"]] = j
                    fresh += 1
            if not fresh:
                break
            nxt = find_next(scan)
            if not nxt or not self.follow(nxt):
                break
        return found

    def single_jd(self, scan):
        title = scan["h1"] or scan["title"]
        if not self.title_ok(title):
            return []
        text = scan["text"]
        return [{"company": self.name, "title": title, "link": scan["url"], "location": "",
                 "fetch": lambda t=text: t}]

    def fetcher(self, link):
        def fetch():
            page = self.ctx.new_page()
            try:
                page.goto(link, timeout=45000, wait_until="domcontentloaded")
                self.settle(page)
                if classify(page.evaluate(SCAN_JS)) in ("login", "create", "blocked"):
                    return ""
                return page.evaluate(MAIN_JS)
            except Exception:
                return ""
            finally:
                page.close()
        return fetch

    # ---- login / account creation
    def handle_auth(self, scan, kind):
        key = vault.site_key(scan["url"])
        n = self.auth_tries.get(key, 0)
        if n >= 3:
            return False
        self.auth_tries[key] = n + 1
        acct = vault.get_site(key)
        if not acct or acct.get("bad") or acct.get("mode") not in ("login", "create", "google"):
            acct = self.ask_account(key)
            if not acct:
                return False
        mode = acct["mode"]
        if mode == "google":
            return self.manual_login(key)
        if mode == "create":
            return self.create_account(scan, kind, key, acct)
        if kind == "create":
            link = next((e for e in scan["els"] if LOGIN_LINK.search(e["text"]) and len(e["text"]) < 40), None)
            if link and self.follow(link):
                return True
            return False
        return self.fill_login(scan, key, acct)

    def ask_account(self, key):
        if not sys.stdin or not sys.stdin.isatty():
            self.say(f"{key} needs an account. Run once in a terminal: "
                     f"python -m scraper.run --company \"{self.name}\" --show")
            return None
        print(f"\n[{self.name}] {key} needs an account and none is saved.")
        print("  l = I already have one (enter email + password)")
        print("  c = create one for me (generated password, saved privately)")
        print("  g = continue with Google (you click through in the browser window)")
        print("  s = skip this company for now")
        choice = input("  choice [l/c/g/s]: ").strip().lower()[:1]
        if choice == "l":
            user = input("  email/username: ").strip()
            pw = getpass.getpass("  password: ")
            return vault.set_site(key, mode="login", username=user, password=pw, bad=False)
        if choice == "c":
            prof = vault.profile()
            if not prof.get("email"):
                vault.set_profile(email=input("  email to use for new accounts: ").strip(),
                                  first=input("  first name: ").strip(),
                                  last=input("  last name: ").strip(),
                                  phone=input("  phone (optional): ").strip())
                prof = vault.profile()
            return vault.set_site(key, mode="create", username=prof["email"],
                                  password=vault.new_password(), bad=False)
        if choice == "g":
            if not self.show:
                print("  Google sign-in needs a visible browser. Rerun with --show.")
                return None
            return vault.set_site(key, mode="google", bad=False)
        return None

    def put(self, i, value):
        if not value:
            return False
        try:
            self.page.locator(f'[data-scan-id="{i["id"]}"]').first.fill(value, timeout=3000)
            return True
        except Exception:
            return False

    def tick(self, i):
        loc = self.page.locator(f'[data-scan-id="{i["id"]}"]').first
        try:
            loc.check(force=True, timeout=2000)
        except Exception:
            try:
                loc.click(force=True, timeout=2000)
            except Exception:
                pass

    def fill_form(self, scan, acct, create):
        prof = vault.profile()
        ident_done = False
        for i in scan["inputs"]:
            t = i["type"]
            blob = " ".join([i["name"], i["ph"], i["aria"], i["label"], i["auto"], i["ac"]]).lower()
            if t == "password":
                self.put(i, acct["password"])
            elif t == "checkbox":
                if create and AGREE.search(blob) and not NOT_AGREE.search(blob):
                    self.tick(i)
            elif t in ("email", "text", "tel"):
                if i["value"] or SEARCH_HINT.search(blob):
                    continue
                if create and re.search(r"\bfirst\b|given", blob):
                    self.put(i, prof.get("first", ""))
                elif create and re.search(r"\blast\b|family|surname", blob):
                    self.put(i, prof.get("last", ""))
                elif re.search(r"phone|mobile", blob):
                    if create:
                        self.put(i, prof.get("phone", ""))
                else:
                    wants = t == "email" or re.search(r"e-?mail|user ?name|login|account|\bid\b", blob)
                    if not wants:
                        wants = not create and not ident_done
                    if wants and (create or not ident_done):
                        self.put(i, acct["username"])
                        ident_done = True

    def submit(self, scan, create):
        pat = SUBMIT_CREATE if create else SUBMIT_LOGIN
        hits = [e for e in scan["els"]
                if pat.search(e["text"]) and len(e["text"]) < 40 and not NOT_SUBMIT.search(e["text"])]
        pick = [e for e in hits if e["tag"] != "a"] or hits
        if pick:
            try:
                self.page.locator(f'[data-scan-id="{pick[-1]["id"]}"]').first.click(timeout=4000)
                return True
            except Exception:
                pass
        try:
            self.page.keyboard.press("Enter")
            return True
        except Exception:
            return False

    def fill_login(self, scan, key, acct):
        for _ in range(3):
            had_pw = any(i["type"] == "password" for i in scan["inputs"])
            self.fill_form(scan, acct, create=False)
            self.submit(scan, create=False)
            self.settle()
            self.page.wait_for_timeout(1500)
            scan = self.scan()
            if classify(scan) not in ("login", "create"):
                vault.set_site(key, bad=False)
                self.save_session()
                self.say(f"logged in to {key}")
                return True
            if not had_pw and any(i["type"] == "password" for i in scan["inputs"]):
                continue
            break
        self.say(f"login to {key} did not work; will ask again next time")
        vault.set_site(key, bad=True)
        return False

    def create_account(self, scan, kind, key, acct):
        if kind == "login":
            link = next((e for e in scan["els"] if CREATE_LINK.search(e["text"]) and len(e["text"]) < 40), None)
            if link and self.follow(link):
                self.page.wait_for_timeout(1000)
                scan = self.scan()
        for _ in range(3):
            self.fill_form(scan, acct, create=True)
            self.submit(scan, create=True)
            self.settle()
            self.page.wait_for_timeout(2000)
            scan = self.scan()
            text = scan["text"][:4000]
            if re.search(r"verify your e-?mail|check your (e-?mail|inbox)|verification (link|code)", text, re.I):
                vault.set_site(key, mode="login")
                self.say(f"{key} sent a verification email to {acct['username']}; confirm it, then rerun")
                return False
            if classify(scan) not in ("login", "create"):
                vault.set_site(key, mode="login", bad=False, created=True)
                self.save_session()
                self.say(f"created account on {key} as {acct['username']}")
                return True
            if re.search(r"already (exists|registered|have an account)|in use", text, re.I):
                vault.set_site(key, mode="login", bad=True)
                self.say(f"an account already exists on {key}; rerun and choose 'l' to enter its password")
                return False
        self.say(f"could not finish creating an account on {key}")
        return False

    def manual_login(self, key):
        if not self.show or not sys.stdin or not sys.stdin.isatty():
            self.say(f"{key} needs Google sign-in: rerun in a terminal with --show")
            return False
        input(f"\n[{self.name}] Sign in on {key} in the browser window, then press Enter here... ")
        self.settle()
        self.save_session()
        vault.set_site(key, mode="google", bad=False)
        return True