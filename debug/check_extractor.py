"""Checks the extractor and pipeline with a fake model and fake link resolver (no Ollama needed)."""
import json

from helper import Checker

c = Checker("extractor")
EMAIL = {"id": "e1", "from_name": "Handshake", "from_addr": "no-reply@x.com", "subject": "Jobs",
         "received_at": "2026-11-30", "body_text": "Software Intern at Acme",
         "urls": [{"url": "https://track.example.com/a", "text": "Software Intern"}]}


def job(**kw):
    base = {"company": "Acme", "job_title": "SWE Intern", "is_full_jd": True, "link_index": 0,
            "job_type": "internship", "job_desc": "Build things.", "department": "",
            "responsibilities": [], "requirements": ["Python"], "application_deadline": "2026-12-15",
            "company_size": "", "industry": "", "location": "Chicago, IL", "recruiter_name": "",
            "recruiter_email": "", "keywords": [], "preferred_skills": [], "required_skills": ["Python"]}
    base.update(kw)
    return base


def reply(*jobs):
    return json.dumps({"jobs": list(jobs)})


def fake_chat(*replies):
    it = iter(replies)
    return lambda model, messages, schema: next(it)


class FakeResolver:
    def __init__(self, page="default"):
        self.calls = 0
        self.page = page

    def resolve(self, url, hint=""):
        self.calls += 1
        if self.page is None:
            return None
        return {"url": "https://acme.com/careers/1", "title": "SWE Intern", "text": "Full text",
                "links": [{"url": "https://acme.com/apply", "text": "Apply"}]}


def t_import():
    global ex, lc, jobdb
    from poller import extractor as ex, llm_client as lc, jobdb


def t_prompt():
    assert "is_full_jd" in ex.SYSTEM_PROMPT


def t_clean():
    assert ex._clean(job(company="Handshake")) is None, "platform accepted as company"
    assert ex._clean(job(job_title="  ")) is None
    j = ex._clean(job(application_deadline="Dec 15", recruiter_email="not-an-email",
                      required_skills=["a"] * 30))
    assert j["application_deadline"] is None and j["recruiter_email"] is None
    assert len(j["required_skills"]) == ex.MAX_LIST
    assert j["department"] is None and j["keywords"] is None


def t_full_email():
    lc.chat = fake_chat(reply(job()))
    ex.linkresolver = FakeResolver()
    jobs = ex.extract(EMAIL)
    assert len(jobs) == 1 and jobs[0]["is_full_jd"]
    assert jobs[0]["link"] == "https://track.example.com/a" and jobs[0]["source_email_id"] == "e1"
    assert ex.linkresolver.calls == 0, "resolver called for a full JD"


def t_follow_link():
    lc.chat = fake_chat(reply(job(is_full_jd=False, job_desc="")),
                        reply(job(is_full_jd=True, job_desc="Real description")))
    ex.linkresolver = FakeResolver()
    j = ex.extract(EMAIL)[0]
    assert j["job_desc"] == "Real description" and j["is_full_jd"]
    assert j["link"] == "https://acme.com/careers/1", j["link"]
    assert ex.linkresolver.calls == 1


def t_hop_limit():
    lc.chat = lambda m, msgs, s: reply(job(is_full_jd=False, job_desc="", requirements=[], required_skills=[]))
    ex.linkresolver = FakeResolver()
    j = ex.extract(EMAIL)[0]
    assert ex.linkresolver.calls == ex.MAX_HOPS, ex.linkresolver.calls
    assert not j["is_full_jd"]


def t_resolver_none():
    lc.chat = fake_chat(reply(job(is_full_jd=False, job_desc="", requirements=[], required_skills=[])))
    ex.linkresolver = FakeResolver(page=None)
    j = ex.extract(EMAIL)[0]
    assert not j["is_full_jd"] and j["link"] == "https://track.example.com/a"


def t_no_resolver():
    lc.chat = fake_chat(reply(job(is_full_jd=False, job_desc="", requirements=[], required_skills=[])))
    ex.linkresolver = None
    assert len(ex.extract(EMAIL)) == 1

def t_digest():
    lc.chat = fake_chat(reply(job(), job(company="Beta", job_title="Data Intern")))
    ex.linkresolver = None
    jobs = ex.extract(EMAIL)
    assert len(jobs) == 2 and not any(j["is_full_jd"] for j in jobs)

def t_bad_link_index():
    lc.chat = fake_chat(reply(job(link_index=99)))
    assert ex.extract(EMAIL)[0]["link"] is None


def t_empty_and_garbage():
    lc.chat = fake_chat(reply())
    assert ex.extract(EMAIL) == []
    lc.chat = fake_chat(*["not json"] * ex.ATTEMPTS)
    assert ex.extract(EMAIL) == []


def t_dedupe():
    lc.chat = fake_chat(reply(job(), job(company="ACME", job_title="swe intern")))
    assert len(ex.extract(EMAIL)) == 1


def t_down_propagates():
    def boom(*a):
        raise lc.ModelUnavailable("down")
    lc.chat = boom
    try:
        ex.extract(EMAIL)
    except lc.ModelUnavailable:
        return
    raise AssertionError("ModelUnavailable was swallowed")


def t_save():
    written = []
    jobdb.add_job = lambda j, *a: written.append(j) or True
    jobs = [ex._clean(job())]
    jobs[0].update(link="https://x.com", source_email_id="e1")
    assert ex.save(jobs, dry_run=True) == 0 and not written, "dry run wrote to the database"
    assert ex.save(jobs, dry_run=False) == 1 and len(written) == 1


def t_pipeline():
    from poller import pipeline, classifier
    classifier.log_result = lambda *a, **k: None       # keep the real log clean
    saved = []
    ex.save = lambda jobs, dry: saved.append((len(jobs), dry))
    ex.extract = lambda email: [object()]
    pipeline.DRY_RUN = True
    classifier.classify = lambda e: {"label": "job_posting", "confidence": 0.9,
                                     "reason": "r", "needs_review": False}
    assert pipeline.handle(EMAIL) == "job_posting" and saved == [(1, True)]
    classifier.classify = lambda e: {"label": "application_status", "confidence": 0.9,
                                     "reason": "r", "needs_review": False}
    assert pipeline.handle(EMAIL) == "application_status" and len(saved) == 1, "extracted a status email"
    classifier.classify = lambda e: {"label": "not_job", "confidence": 0.9,
                                     "reason": "r", "needs_review": False}
    assert pipeline.handle(EMAIL) == "not_job" and len(saved) == 1


for name, fn in [("modules import", t_import), ("prompt file loads", t_prompt),
                 ("cleaning rules", t_clean), ("full JD in email: no resolver call", t_full_email),
                 ("partial job -> follows link and merges page", t_follow_link),
                 ("stops at max_resolver_hops", t_hop_limit),
                 ("resolver finds nothing -> keeps partial job", t_resolver_none),
                 ("works with no resolver built", t_no_resolver),
                 ("bad link_index -> no link", t_bad_link_index),
                 ("empty or garbage output -> []", t_empty_and_garbage),
                 ("duplicate jobs in one email merged", t_dedupe),
                 ("digest is never a full JD", t_digest),
                 ("model-down error propagates", t_down_propagates),
                 ("save respects dry-run", t_save),
                 ("pipeline routing", t_pipeline)]:   # keep last: it replaces ex.extract and ex.save
    c.run(name, fn)
c.finish()