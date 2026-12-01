"""Talks to the Ollama server. Every model call in the project goes through here.

Calls made while handling a real email are logged in full, as training data for llm/.
"""
import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from poller import config
from poller import progress

M = config.cfg["model"]
BASE_URL = M["base_url"].rstrip("/")
TIMEOUT = M["timeout_seconds"]
TEMPERATURE = M["temperature"]
THINK = M["think"]
NUM_CTX = M["num_ctx"]   # one value for every call: changing it makes Ollama reload the model
LOG_CALLS = M["log_calls"]
CALL_LOG = config.path("call_log")
PROMPT_DIR = Path(__file__).with_name("prompts")

context = {}   # set by the pipeline (email_id). Calls are only logged while it is set.
_roles = {}    # system prompt text -> prompt name, filled by prompt()
raw_input = None   # set before chat(): the unformatted input, so trainers can re-format it


class ModelUnavailable(RuntimeError):
    """Ollama is unreachable or returned an error. The poller stops the cycle and retries later."""


class InputTooLong(RuntimeError):
    """The input doesn't fit in num_ctx. Only that email fails; the cycle carries on."""


def prompt(name):
    """Load poller/prompts/<name>.txt and remember which role it belongs to."""
    text = (PROMPT_DIR / f"{name}.txt").read_text(encoding="utf-8").strip()
    _roles[text] = name
    return text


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


def _log_call(model, messages, reply, raw):
    """Append one call to the log. A logging problem never breaks the pipeline."""
    if not LOG_CALLS or not context:
        return
    system = next((m["content"] for m in messages if m["role"] == "system"), None)
    row = {
        **context,
        "input": raw,
        "logged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "role": _roles.get(system, "unknown"),
        "model": model,
        "messages": messages,
        "output": reply["message"]["content"],
        "prompt_tokens": reply.get("prompt_eval_count"),
        "output_tokens": reply.get("eval_count"),
    }
    try:
        with open(CALL_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"   WARNING: could not write the call log: {e}")


def chat(model, messages, schema):
    """Send messages, force the reply to match `schema`, return the raw text (JSON)."""
    global raw_input
    raw, raw_input = raw_input, None
    payload = {
        "model": model, "messages": messages, "stream": False,
        "format": schema, "think": THINK,
        "options": {"temperature": TEMPERATURE, "num_ctx": NUM_CTX},
        "truncate": False,   # by default Ollama silently drops part of a long input
    }
    try:
        try:
            r = _post("/api/chat", payload)
        except ModelUnavailable as e:
            # Some models reject the "think" flag; retry once without it.
            if "think" not in str(e).lower():
                raise
            payload.pop("think")
            r = _post("/api/chat", payload)
    except ModelUnavailable as e:
        if re.search(r"context (length|size)|available context", str(e), re.I):
            raise InputTooLong(f"input is longer than num_ctx={NUM_CTX}: {e}") from e
        raise
    progress.note(f"model {model}: {r.get('total_duration', 0) / 1e9:.1f}s total, "
                  f"{r.get('load_duration', 0) / 1e9:.1f}s loading, "
                  f"{r.get('prompt_eval_count', 0)} tokens in, "
                  f"{r.get('eval_count', 0)} tokens generated")
    _log_call(model, messages, r, raw)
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