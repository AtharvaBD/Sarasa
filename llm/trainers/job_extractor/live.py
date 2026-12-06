"""Label job extractor examples. Corrections open in your editor.

Usage (from sarasa/):
    python -m llm.trainers.job_extractor.live
"""
import json
import sys
from functools import lru_cache

import requests

from llm.trainers.common import live
from llm.trainers.job_extractor.train import SCHEMA, messages

KEYS = "e=edit"
PROPS = SCHEMA["properties"]["jobs"]["items"]["properties"]
TYPES = {"string": str, "boolean": bool, "integer": int, "array": list}
EMPTY = {"string": "", "boolean": False, "integer": -1, "array": []}


def order(examples):
    return examples


@lru_cache(maxsize=256)
def final_url(url):
    """Follow redirects so tracking links show where they really go."""
    try:
        r = requests.get(url, allow_redirects=True, timeout=8, stream=True,
                         headers={"User-Agent": "Mozilla/5.0"})
        end = r.url
        r.close()
        return end
    except requests.RequestException:
        return url


def show(inp, guess):
    links = inp.get("links") or []
    live.show(f"[{inp['kind']}]\n{inp['meta']}\n\n{inp['text'][:1500]}\n")
    picked = {j.get("link_index", -1) for j in (guess or {}).get("jobs", [])}
    for i, link in enumerate(links):
        mark = "*" if i in picked else " "
        live.show(f"{mark}[{i}] {link['url'][:120]}  {link.get('text', '')[:50]}")
    # Only resolve links the guess picked (the ones the extractor would follow anyway)
    for i in sorted(picked):
        if 0 <= i < len(links):
            live.show(f"   [{i}] resolves to: {final_url(links[i]['url'])}")
    live.show("\nGUESS:\n" + json.dumps(guess, indent=2, ensure_ascii=False))
    live.show('\n(to fix the link: set "link_index" to the number above, '
              'or paste the URL, e.g. the final WayUp one)')



def correct(key, inp, guess):
    if key != "e":
        return None
    start = guess if guess and guess.get("jobs") else {
        "jobs": [{name: EMPTY[p["type"]] for name, p in PROPS.items()}]}
    return live.edit_json(start, lambda a: check(a, inp))


def to_index(value, links):
    """Accept an int, or a URL that matches a link directly or after redirects."""
    if not isinstance(value, str):
        return value
    want = value.strip().rstrip("/")
    for i, l in enumerate(links):
        if l["url"].rstrip("/") == want:
            return i
    for i, l in enumerate(links):
        if final_url(l["url"]).rstrip("/") == want:
            return i
    raise ValueError(f"link_index: no link in this example matches {value[:80]}")


def check(answer, inp):
    links = inp.get("links") or []
    jobs = answer.get("jobs") if isinstance(answer, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(j, dict) for j in jobs):
        raise ValueError('expected {"jobs": [ {...}, ... ]}')
    clean = []
    for job in jobs:
        unknown = set(job) - set(PROPS)
        if unknown:
            raise ValueError(f"unknown field(s): {', '.join(sorted(unknown))}")
        row = {}
        for name, p in PROPS.items():
            value = job.get(name)
            value = EMPTY[p["type"]] if value is None else value
            if name == "link_index":
                value = to_index(value, links)
                if not (isinstance(value, int) and -1 <= value < len(links)):
                    raise ValueError(f"link_index must be -1..{len(links) - 1}")
            if type(value) is not TYPES[p["type"]]:
                raise ValueError(f"{name} must be of type {p['type']}")
            row[name] = value
        clean.append(row)
    return {"jobs": clean}


if __name__ == "__main__":
    live.run("job_extractor", sys.modules[__name__])