"""Checks the link resolver with a fake browser (no Playwright launch, no network)."""
import json

from helper import Checker

c = Checker("linkresolver")
LONG = "word " * 200   # 1000 chars, above min_page_chars


class FakePage:
    def __init__(self, url, text="", title="T", anchors=()):
        self.url, self._text, self._title, self._anchors = url, text, title, list(anchors)
        self.closed = False

    def goto(self, url, **kw): pass
    def wait_for_load_state(self, *a, **k): pass
    def inner_text(self, sel): return self._text
    def title(self): return self._title
    def eval_on_selector_all(self, sel, js): return self._anchors
    def close(self): self.closed = True
    def get_by_role(self, *a, **k): raise RuntimeError("no button")


class FakeCtx:
    def __init__(self, *pages): self.pages = list(pages)
    def new_page(self): return self.pages.pop(0)


def pick(choice):
    return lambda m, msgs, s: json.dumps({"reason": "r", "choice": choice})


def t_import():
    global lr, lc
    from poller import linkresolver as lr, llm_client as lc
    lr.PAGE_DELAY = 0
    lr.CLICK_BUTTONS = False


def t_safe():
    for bad in ("file:///etc/passwd", "ftp://a.com/x", "http://localhost:8000/", "http://127.0.0.1/",
                "http://192.168.1.5/", "http://10.0.0.1/", "http://printer.local/"):
        assert not lr._safe(bad), bad
    assert lr._safe("https://acme.com/jobs/1")


def t_junk():
    assert lr._is_junk("https://acme.com/unsubscribe?id=1")
    assert lr._is_junk("https://www.facebook.com/acme")
    assert lr._is_junk("https://acme.com/x", "Manage email preferences")
    assert not lr._is_junk("https://acme.com/careers/1", "Apply now")


def t_links():
    anchors = [{"text": "Home", "href": "https://acme.com/"},
               {"text": "Unsubscribe", "href": "https://acme.com/unsub"},
               {"text": "Follow us", "href": "https://facebook.com/acme"},
               {"text": "x", "href": "mailto:a@b.com"},
               {"text": "Local", "href": "http://localhost:8000/a"},
               {"text": "Apply now", "href": "https://acme.com/apply/1"},
               {"text": "Apply now", "href": "https://acme.com/apply/1"},
               {"text": "Self", "href": "https://acme.com/page"}]
    urls = [l["url"] for l in lr._clean_links(anchors, "https://acme.com/page")]
    assert urls == ["https://acme.com/apply/1", "https://acme.com/"], urls
    old, lr.MAX_PAGE_LINKS = lr.MAX_PAGE_LINKS, 1
    try:
        assert len(lr._clean_links(anchors, "")) == 1
    finally:
        lr.MAX_PAGE_LINKS = old


def t_pick():
    cands = [{"url": "https://a.com/1", "text": "x"}, {"url": "https://a.com/2", "text": "y"}]
    snap = {"title": "T", "text": "body"}
    lc.chat = pick(1)
    assert lr._llm_pick(snap, cands, "Acme Intern") == "https://a.com/2"
    for bad in (pick(-1), pick(5), lambda m, msgs, s: "garbage"):
        lc.chat = bad
        assert lr._llm_pick(snap, cands, "h") is None


def t_rejects():
    def boom():
        raise AssertionError("browser launched for a bad link")
    lr._context = boom
    for u in ("file:///etc/passwd", "http://localhost/x", "http://192.168.0.1/",
              "https://acme.com/unsubscribe?id=1", ""):
        assert lr.resolve(u, "x") is None, u


def t_good_page():
    page = FakePage("https://acme.com/jobs/1", LONG, "SWE Intern",
                    [{"text": "Apply", "href": "https://acme.com/apply"}])
    lr._context = lambda: FakeCtx(page)
    snap = lr.resolve("https://t.example.com/x", "Acme SWE")
    assert snap["url"] == "https://acme.com/jobs/1" and snap["title"] == "SWE Intern"
    assert page.closed and snap["links"][0]["url"] == "https://acme.com/apply"


def t_follow_apply():
    thin = FakePage("https://t.example.com/r", "Redirecting...", "",
                    [{"text": "Apply on company site", "href": "https://acme.com/job/9"}])
    real = FakePage("https://acme.com/job/9", LONG, "Job")
    lr._context = lambda: FakeCtx(thin, real)
    snap = lr.resolve("https://t.example.com/r", "Acme")
    assert snap["url"] == "https://acme.com/job/9" and thin.closed and real.closed


def t_thin_no_link():
    thin = FakePage("https://acme.com/loading", "short", "")
    lr._context = lambda: FakeCtx(thin)
    assert lr.resolve("https://t.example.com/r", "Acme")["url"] == "https://acme.com/loading"


def t_login_wall():
    page = FakePage("https://app.joinhandshake.com/login", LONG)
    lr._context = lambda: FakeCtx(page)
    assert lr.resolve("https://app.joinhandshake.com/jobs/1", "Acme") is None and page.closed


def t_model_pick_follows():
    thin = FakePage("https://x.example.com/r", "short", "",
                    [{"text": "Details", "href": "https://a.com/1"}, {"text": "More", "href": "https://a.com/2"}])
    real = FakePage("https://a.com/2", LONG)
    lr._context = lambda: FakeCtx(thin, real)
    lc.chat = pick(1)
    assert lr.resolve("https://x.example.com/r", "Acme")["url"] == "https://a.com/2"


def t_model_down():
    thin = FakePage("https://x.example.com/r", "short", "",
                    [{"text": "Details", "href": "https://a.com/1"}, {"text": "More", "href": "https://a.com/2"}])
    lr._context = lambda: FakeCtx(thin)

    def boom(*a):
        raise lc.ModelUnavailable("down")
    lc.chat = boom
    try:
        lr.resolve("https://x.example.com/r", "Acme")
    except lc.ModelUnavailable:
        return
    raise AssertionError("ModelUnavailable was swallowed")


for name, fn in [("module imports", t_import), ("unsafe URLs rejected", t_safe),
                 ("junk links detected", t_junk), ("link cleaning, order and cap", t_links),
                 ("model pick parsing", t_pick), ("bad links never launch the browser", t_rejects),
                 ("substantial page returned as is", t_good_page),
                 ("thin page -> follows the single apply link", t_follow_apply),
                 ("thin page, nothing to follow -> keeps it", t_thin_no_link),
                 ("login wall -> None", t_login_wall),
                 ("thin page -> model picks the link", t_model_pick_follows),
                 ("model-down error propagates", t_model_down)]:
    c.run(name, fn)
c.finish()