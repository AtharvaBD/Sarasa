"""Talks to the Ollama server. Every model call in the project goes through here."""
import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from poller import config
from poller import progress

M = config.cfg["model"]
BASE_URL = M["base_url"].rstrip("/")
TIMEOUT = M["timeout_seconds"]
TEMPERATURE = M["temperature"]
THINK = M["think"]
PROMPT_DIR = Path(__file__).with_name("prompts")


class ModelUnavailable(RuntimeError):
    """Ollama is unreachable or returned an error. The poller stops the cycle and retries later."""


def prompt(name):
    """Load poller/prompts/<name>.txt."""
    return (PROMPT_DIR / f"{name}.txt").read_text(encoding="utf-8").strip()


def _post(path, payload):
    req = urllib.request.Request(
        BASE_URL + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        raise ModelUnavailable(f"HTTP {e.code} from {path}: {body}") from e
    except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
        raise ModelUnavailable(f"Can't reach Ollama at {BASE_URL}: {e}") from e


def chat(model, messages, schema):
    """Send messages, force the reply to match `schema`, return the raw text (JSON)."""
    payload = {
        "model": model, "messages": messages, "stream": False,
        "format": schema, "think": THINK,
        "options": {"temperature": TEMPERATURE},
    }
    try:
        r = _post("/api/chat", payload)
    except ModelUnavailable as e:
        # Some models reject the "think" flag; retry once without it.
        if "think" not in str(e).lower():
            raise
        payload.pop("think")
        r = _post("/api/chat", payload)
    progress.note(f"model {model}: {r.get('total_duration', 0) / 1e9:.1f}s total, "
                  f"{r.get('load_duration', 0) / 1e9:.1f}s loading, "
                  f"{r.get('eval_count', 0)} tokens generated")
    return r["message"]["content"]


def parse_json(raw):
    """Model text -> dict. Tolerates <think> blocks and text around the JSON."""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.S).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object in model output")
        return json.loads(raw[start:end + 1])