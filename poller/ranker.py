"""Ranks saved jobs 1-5 by how close they are to your profile.

Uses embeddings (a list of numbers that captures meaning). No text is generated.
Score = (1 - w) * fit to your skills/experience/projects + w * best match to one of your interests.

Usage (from sarasa/):
    python -m poller.ranker              # rank every job with no rank yet
    python -m poller.ranker --all        # re-rank everything
    python -m poller.ranker --job 42     # rank one job
    python -m poller.ranker --scores     # print raw scores to calibrate thresholds; saves nothing
"""
import argparse
import json
import math
import urllib.request
from pathlib import Path

from poller import config, jobdb

ROOT = Path(__file__).resolve().parent.parent
PROFILE_PATH = ROOT / "systemdata" / "profile.json"

DEFAULTS = {
    "embed_model": "nomic-embed-text",
    "top_k": 3,                              # average the best k skills/experience/project matches
    "interest_weight": 0.25,                 # share of the score that comes from interests (0 turns it off)
    "thresholds": [0.45, 0.55, 0.62, 0.70],  # score cutoffs for ranks 2, 3, 4, 5 (calibrate with --scores)
    "fulltime_penalty": 0.08,                # full-time postings lose this much score
    "max_job_chars": 2000,
    "batch": 16,
}


class RankerError(RuntimeError):
    pass


def _cfg():
    return {**DEFAULTS, **config.cfg.get("ranker", {})}


def _host():
    m = config.cfg.get("model", {})
    for key in ("host", "base_url", "url", "address"):
        if m.get(key):
            h = str(m[key]).rstrip("/")
            return h[:-4] if h.endswith("/api") else h
    return "http://localhost:11434"


def embed(texts):
    """Returns one unit-length vector per text (so cosine similarity is a dot product)."""
    body = json.dumps({"model": _cfg()["embed_model"], "input": texts}).encode()
    req = urllib.request.Request(f"{_host()}/api/embed", data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            vecs = json.load(r)["embeddings"]
    except Exception as e:
        raise RankerError(f"embedding call failed ({e}). Is Ollama up and "
                          f"'{_cfg()['embed_model']}' pulled?") from e
    out = []
    for v in vecs:
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


# ---------- profile ----------

def load_profile():
    """Returns (fit_chunks, interests). fit_chunks is [(label, text)], interests is [str]."""
    if not PROFILE_PATH.exists():
        raise RankerError(f"missing {PROFILE_PATH}")
    p = json.loads(PROFILE_PATH.read_text(encoding="utf-8"))
    chunks = []
    for s in p.get("skills", []):
        cat = s.get("category", "Skills")
        chunks.append((f"Skills: {cat}", f"{cat}: " + ", ".join(s.get("items", []))))
    for e in p.get("experience", []):
        text = f"{e.get('title', '')} at {e.get('company', '')}. " + " ".join(e.get("bullets", []))
        chunks.append((f"Experience: {e.get('company', '?')}", text))
    for pr in p.get("projects", []):
        chunks.append((f"Project: {pr.get('name', '?')}",
                       f"{pr.get('name', '')}. " + " ".join(pr.get("bullets", []))))
    if not chunks:
        raise RankerError("profile.json has no skills, experience or projects")
    interests = [str(i).strip() for i in p.get("interests", []) if str(i).strip()]
    return chunks, interests


_profile = None   # embedded once per run


def _get_profile():
    global _profile
    if _profile is None:
        chunks, interests = load_profile()
        vecs = embed([c[1] for c in chunks] + [f"Interested in {i}" for i in interests])
        _profile = {
            "labels": [c[0] for c in chunks],
            "vecs": vecs[:len(chunks)],
            "interests": interests,
            "interest_vecs": vecs[len(chunks):],
        }
    return _profile


# ---------- jobs ----------

def _as_list(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return [v]
    return v if isinstance(v, list) else []


def job_text(job):
    parts = [f"Title: {job['job_title']}"]
    if job["job_type"]:
        parts.append(f"Type: {job['job_type']}")
    for label, key in (("Required skills", "required_skills"), ("Preferred skills", "preferred_skills"),
                       ("Responsibilities", "responsibilities"), ("Requirements", "requirements")):
        items = _as_list(job[key])
        if items:
            parts.append(f"{label}: " + "; ".join(str(i) for i in items))
    if job["job_desc"]:
        parts.append(f"Description: {job['job_desc']}")
    return "\n".join(parts)[:_cfg()["max_job_chars"]]


def _to_rank(score):
    return 1 + sum(1 for t in _cfg()["thresholds"] if score >= t)


def _score(job, vec):
    c = _cfg()
    prof = _get_profile()

    # how well the job fits your skills, experience and projects
    sims = sorted(((_dot(vec, pv), lab) for pv, lab in zip(prof["vecs"], prof["labels"])), reverse=True)
    top = sims[:max(1, c["top_k"])]
    fit = sum(s for s, _ in top) / len(top)
    reason = "closest to " + "; ".join(lab for _, lab in top[:2])

    # how well the job matches your best-fitting interest
    score = fit
    w = c["interest_weight"]
    if prof["interests"] and w > 0:
        isim, interest = max((_dot(vec, iv), name)
                             for iv, name in zip(prof["interest_vecs"], prof["interests"]))
        score = (1 - w) * fit + w * isim
        reason += f"; interest: {interest}"

    # full-time postings rank lower when you want internships and co-ops
    jt = (job["job_type"] or "").lower()
    if jt and not any(x in jt for x in ("intern", "co-op", "coop", "co op")):
        score -= c["fulltime_penalty"]

    return score, f"{reason} (score {score:.2f})"


def rank_jobs(rows, save=True):
    """Scores each job row. Returns [(job, rank, score, reason)]; saves to the db if save."""
    rows = list(rows)
    results = []
    step = _cfg()["batch"]
    for i in range(0, len(rows), step):
        batch = rows[i:i + step]
        vecs = embed([job_text(j) for j in batch])
        for job, vec in zip(batch, vecs):
            score, reason = _score(job, vec)
            rank = _to_rank(score)
            if save:
                jobdb.set_rank(job["id"], rank, score, reason)
            results.append((job, rank, score, reason))
    return results


def rank_new():
    """Ranks every job that has no rank yet. Returns how many were ranked."""
    return len(rank_jobs(jobdb.unranked_jobs()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--all", action="store_true", help="re-rank every job")
    ap.add_argument("--job", type=int, help="rank one job id")
    ap.add_argument("--scores", action="store_true", help="print raw scores, save nothing")
    a = ap.parse_args()
    jobdb.init_db()
    try:
        if a.job:
            job = jobdb.get_job(a.job)
            rows = [job] if job else []
        elif a.all or a.scores:
            rows = jobdb.list_jobs()
        else:
            rows = jobdb.unranked_jobs()
        if not rows:
            print("nothing to rank")
        else:
            res = rank_jobs(rows, save=not a.scores)
            for job, rank, score, reason in sorted(res, key=lambda r: -r[2]):
                print(f"{score:.3f}  rank {rank}  #{job['id']:<4} {job['company'][:22]:<22} | "
                      f"{job['job_title'][:40]}\n         {reason}")
            print(f"{len(res)} jobs {'scored (not saved)' if a.scores else 'ranked'}")
    except RankerError as e:
        raise SystemExit(f"ranker: {e}")