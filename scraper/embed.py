"""Text embeddings from the local Ollama server, used to rank links and buttons."""
import json
import math
import os
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
if not HOST.startswith("http"):
    HOST = "http://" + HOST
MODEL = os.environ.get("SCRAPER_EMBED_MODEL", "nomic-embed-text")

_cache = {}
_broken = False


def available():
    return not _broken


def _post(path, body):
    req = urllib.request.Request(HOST + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode())


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _embed(texts):
    global _broken
    if _broken:
        return None
    need = [t for t in dict.fromkeys(texts) if t not in _cache]
    for i in range(0, len(need), 64):
        chunk = need[i:i + 64]
        try:
            vecs = _post("/api/embed", {"model": MODEL, "input": chunk})["embeddings"]
        except Exception:
            try:
                vecs = [_post("/api/embeddings", {"model": MODEL, "prompt": t})["embedding"] for t in chunk]
            except Exception:
                _broken = True
                print(f"  (embeddings unavailable: run `ollama pull {MODEL}`; using keyword ranking)", flush=True)
                return None
        for t, v in zip(chunk, vecs):
            _cache[t] = _norm(v)
    return [_cache[t] for t in texts]


def similarities(query, texts):
    """Cosine similarity of the query to each text. All zeros if embeddings are unavailable."""
    if not texts:
        return []
    qp, dp = ("search_query: ", "search_document: ") if "nomic" in MODEL else ("", "")
    q = _embed([qp + query])
    d = _embed([dp + t for t in texts])
    if not q or not d:
        return [0.0] * len(texts)
    return [sum(a * b for a, b in zip(q[0], v)) for v in d]