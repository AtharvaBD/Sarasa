"""Checks jobdb.py against a throwaway temp database (your real jobs.db is never touched)."""
import json
import tempfile
from pathlib import Path

from helper import Checker

c = Checker("jobdb")
tmp = tempfile.TemporaryDirectory()
DB = str(Path(tmp.name) / "test.db")

def t_import():
    global jobdb
    from poller import jobdb

def t_init():
    jobdb.init_db(DB)
    jobdb.init_db(DB)  # running twice must be safe
    assert Path(DB).exists()

def t_columns():
    with jobdb.connect(DB) as conn:
        have = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
    missing = set(jobdb.COLUMNS) - have
    assert not missing, f"missing columns: {missing}"

def t_add():
    ok = jobdb.add_job({"company": "Acme", "job_title": "SWE Intern",
                        "link": "https://acme.com/j/1?utm_source=x",
                        "required_skills": ["Python", "SQL"]}, DB)
    assert ok is True

def t_dedupe():
    ok = jobdb.add_job({"company": "ACME ", "job_title": "swe intern",
                        "link": "https://acme.com/j/1/?utm_campaign=y#top"}, DB)
    assert ok is False, "duplicate was inserted"

def t_count():
    assert jobdb.count_jobs(DB) == 1, jobdb.count_jobs(DB)

def t_link_clean():
    row = jobdb.list_jobs(DB)[0]
    assert row["link"] == "https://acme.com/j/1", row["link"]

def t_lists_json():
    row = jobdb.list_jobs(DB)[0]
    assert json.loads(row["required_skills"]) == ["Python", "SQL"]

def t_first_seen():
    assert jobdb.list_jobs(DB)[0]["first_seen"], "first_seen not set"

def t_missing_fields():
    assert jobdb.add_job({"company": "NoTitle"}, DB) is False
    assert jobdb.add_job({"job_title": "NoCompany"}, DB) is False
    assert jobdb.count_jobs(DB) == 1

def t_applied():
    jid = jobdb.list_jobs(DB)[0]["id"]
    jobdb.set_applied(jid, True, DB)
    assert jobdb.get_job(jid, DB)["applied_at"], "applied_at not set"
    jobdb.set_applied(jid, False, DB)
    assert jobdb.get_job(jid, DB)["applied_at"] is None

def t_processed():
    assert jobdb.is_processed("msg1", DB) is False
    jobdb.mark_processed("msg1", "not_job", "thread1", DB)
    assert jobdb.is_processed("msg1", DB) is True
    jobdb.mark_processed("msg1", "job_posting", "thread1", DB)  # must not raise or overwrite

def t_export():
    out = str(Path(tmp.name) / "out.csv")
    assert jobdb.export_csv(out, DB) == 1
    assert Path(out).read_text(encoding="utf-8").startswith("id,company")

for name, fn in [("jobdb imports", t_import), ("init_db creates db (and is repeatable)", t_init),
                 ("all COLUMNS exist in table", t_columns), ("add_job inserts", t_add),
                 ("duplicate is rejected", t_dedupe), ("count is 1", t_count),
                 ("tracking params stripped from link", t_link_clean),
                 ("list fields stored as JSON", t_lists_json), ("first_seen auto-filled", t_first_seen),
                 ("rows missing company/title rejected", t_missing_fields),
                 ("set_applied sets and clears", t_applied),
                 ("processed_emails tracking", t_processed), ("export_csv works", t_export)]:
    c.run(name, fn)

tmp.cleanup()
c.finish()