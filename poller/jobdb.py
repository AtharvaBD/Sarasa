"""SQLite storage for the job pipeline.

Usage (from sarasa/):
    python -m poller.jobdb init
    python -m poller.jobdb list [rank]
    python -m poller.jobdb unranked
    python -m poller.jobdb count
    python -m poller.jobdb export out.csv
    python -m poller.jobdb applied <id> 1|0
"""
import csv
import json
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

from poller import config

DB_PATH = config.path("database")
JOURNAL_MODE = config.cfg["db"]["journal_mode"]
_TRACKING = set(config.cfg["db"]["tracking_params"])

# To add a field later: add one line here. init_db() adds the column to an existing database.
COLUMNS = {
    "company":              "TEXT NOT NULL",
    "job_title":            "TEXT NOT NULL",
    "link":                 "TEXT",
    "job_type":             "TEXT",   # internship, co-op, full-time, research...
    "job_desc":             "TEXT",
    "department":           "TEXT",
    "responsibilities":     "TEXT",   # JSON list
    "requirements":         "TEXT",   # JSON list
    "application_deadline": "TEXT",   # YYYY-MM-DD if known
    "company_size":         "TEXT",
    "industry":             "TEXT",
    "location":             "TEXT",
    "recruiter_name":       "TEXT",
    "recruiter_email":      "TEXT",
    "keywords":             "TEXT",   # JSON list
    "preferred_skills":     "TEXT",   # JSON list
    "required_skills":      "TEXT",   # JSON list
    "source_email_id":      "TEXT",
    "first_seen":           "TEXT",   # when we saw the posting (UTC ISO)
    "applied_at":           "TEXT",   # date you marked it applied, or NULL
    "source":               "TEXT",   # gmail, manual-link, scraper:<board>
    # ranking (filled by poller/ranker.py)
    "job_rank":             "INTEGER",  # 1-5, 5 = best fit; NULL = not ranked yet
    "rank_score":           "REAL",     # raw similarity score behind the rank
    "rank_reason":          "TEXT",     # short explanation
    "ranked_at":            "TEXT",     # UTC ISO
    # generated resume (filled by resumegenerator); paths relative to the project root
    "resume_path":          "TEXT",
    "cover_letter_path":    "TEXT",
    "resume_generated_at":  "TEXT",     # UTC ISO
    "cover_letter_generated_at": "TEXT",   # UTC ISO
}
LIST_FIELDS = {"responsibilities", "requirements", "keywords",
               "preferred_skills", "required_skills"}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect(path=DB_PATH):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA journal_mode = {JOURNAL_MODE}")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(path=DB_PATH):
    cols_sql = ",\n    ".join(f"{name} {typ}" for name, typ in COLUMNS.items())
    with connect(path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS processed_emails ("
            "email_id TEXT PRIMARY KEY, thread_id TEXT, "
            "classification TEXT NOT NULL, processed_at TEXT NOT NULL)"
        )
        conn.execute(
            f"CREATE TABLE IF NOT EXISTS jobs (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    {cols_sql}\n)"
        )
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)")}
        for name, typ in COLUMNS.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {typ.replace(' NOT NULL', '')}")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_unique "
            "ON jobs(lower(company), lower(job_title), COALESCE(link, ''))"
        )


def canonical_url(url):
    """Drop tracking params and fragments so the same listing dedupes."""
    if not url:
        return ""
    p = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(p.query) if k.lower() not in _TRACKING]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"),
                       urlencode(query), ""))


# ---------- processed emails ----------

def is_processed(email_id, path=DB_PATH):
    with connect(path) as conn:
        return conn.execute("SELECT 1 FROM processed_emails WHERE email_id = ?",
                            (email_id,)).fetchone() is not None


def mark_processed(email_id, classification, thread_id=None, path=DB_PATH):
    with connect(path) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO processed_emails "
            "(email_id, thread_id, classification, processed_at) VALUES (?, ?, ?, ?)",
            (email_id, thread_id, classification, _now()),
        )


# ---------- jobs ----------

def add_job_id(job, path=DB_PATH):
    """Insert one job from a dict of COLUMNS fields.

    Returns the new job's id if added, or None if it was a duplicate or lacked a
    company/title. Unknown keys are ignored. List fields may be Python lists
    (stored as JSON).
    """
    company = (job.get("company") or "").strip()
    title = (job.get("job_title") or "").strip()
    if not company or not title:
        return None

    row = {}
    for name in COLUMNS:
        v = job.get(name)
        if name in LIST_FIELDS and isinstance(v, (list, tuple)):
            v = json.dumps(list(v), ensure_ascii=False)
        row[name] = v
    row["company"], row["job_title"] = company, title
    row["link"] = canonical_url(row["link"]) or None
    row["first_seen"] = row["first_seen"] or _now()
    row["applied_at"] = None

    names = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with connect(path) as conn:
        cur = conn.execute(f"INSERT OR IGNORE INTO jobs ({names}) VALUES ({marks})",
                           list(row.values()))
        return cur.lastrowid if cur.rowcount == 1 else None


def add_job(job, path=DB_PATH):
    """Same as add_job_id, but returns True if added and False if duplicate or invalid."""
    return add_job_id(job, path) is not None

_ORDERS = {
    "new":  "first_seen DESC",
    "rank": "job_rank IS NULL, job_rank DESC, rank_score DESC, first_seen DESC",
}

def list_jobs(path=DB_PATH, order="new"):
    """order: 'new' (newest first, default) or 'rank' (best rank first, unranked last)."""
    sql = f"SELECT * FROM jobs ORDER BY {_ORDERS.get(order, _ORDERS['new'])}"
    with connect(path) as conn:
        return conn.execute(sql).fetchall()


def unranked_jobs(path=DB_PATH):
    with connect(path) as conn:
        return conn.execute(
            "SELECT * FROM jobs WHERE job_rank IS NULL ORDER BY first_seen"
        ).fetchall()


def get_job(job_id, path=DB_PATH):
    with connect(path) as conn:
        return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def count_jobs(path=DB_PATH):
    with connect(path) as conn:
        return conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]


def set_applied(job_id, applied=True, path=DB_PATH):
    with connect(path) as conn:
        conn.execute("UPDATE jobs SET applied_at = ? WHERE id = ?",
                     (datetime.now().date().isoformat() if applied else None, job_id))


def set_rank(job_id, rank, score=None, reason=None, path=DB_PATH):
    """Save a 1-5 rank (clamped), the raw score and a short reason."""
    rank = max(1, min(5, int(rank)))
    with connect(path) as conn:
        conn.execute(
            "UPDATE jobs SET job_rank = ?, rank_score = ?, rank_reason = ?, ranked_at = ? "
            "WHERE id = ?",
            (rank, score, (reason or "")[:300] or None, _now(), job_id),
        )


def set_resume(job_id, resume_path, cover_letter_path=None, generated_at=None, path=DB_PATH):
    """Record where a job's resume is (paths relative to the project root).
    A cover letter path already saved is kept unless a new one is passed."""
    with connect(path) as conn:
        conn.execute(
            "UPDATE jobs SET resume_path = ?, cover_letter_path = COALESCE(?, cover_letter_path), "
            "resume_generated_at = ? WHERE id = ?",
            (resume_path, cover_letter_path, generated_at or _now(), job_id),
        )


def set_cover_letter(job_id, cover_letter_path, generated_at=None, path=DB_PATH):
    """Record where a job's cover letter is (path relative to the project root)."""
    with connect(path) as conn:
        conn.execute(
            "UPDATE jobs SET cover_letter_path = ?, cover_letter_generated_at = ? WHERE id = ?",
            (cover_letter_path, generated_at or _now(), job_id),
        )


def clear_resume(job_id, path=DB_PATH):
    """Forget a job's resume. The cover letter is left alone."""
    with connect(path) as conn:
        conn.execute("UPDATE jobs SET resume_path = NULL, resume_generated_at = NULL WHERE id = ?",
                     (job_id,))


def clear_cover_letter(job_id, path=DB_PATH):
    with connect(path) as conn:
        conn.execute("UPDATE jobs SET cover_letter_path = NULL, cover_letter_generated_at = NULL "
                     "WHERE id = ?", (job_id,))


def export_csv(out_path, path=DB_PATH):
    rows = list_jobs(path)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id"] + list(COLUMNS))
        for r in rows:
            w.writerow([r["id"]] + [r[c] for c in COLUMNS])
    return len(rows)


def _print(rows):
    if not rows:
        print("(no rows)")
        return
    for r in rows:
        rank = f"{r['job_rank']}/5" if r["job_rank"] else " - "
        resume = " [resume]" if r["resume_path"] else ""
        print(f"#{r['id']:<4} {rank:<4} {(r['first_seen'] or '-')[:10]} | {r['company'][:24]:<24} | "
              f"{r['job_title'][:40]}{resume}\n        {r['link'] or '(no link)'}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "init"
    init_db()
    if cmd == "init":
        print(f"Initialized {DB_PATH}")
    elif cmd == "list":
        _print(list_jobs(order="rank" if "rank" in sys.argv[2:] else "new"))
    elif cmd == "unranked":
        _print(unranked_jobs())
    elif cmd == "count":
        print(count_jobs())
    elif cmd == "export":
        print(f"Exported {export_csv(sys.argv[2] if len(sys.argv) > 2 else 'jobs.csv')} rows")
    elif cmd == "applied":
        set_applied(int(sys.argv[2]), sys.argv[3] == "1")
        print("ok")
    else:
        print(__doc__)