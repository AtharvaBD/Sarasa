"""Email classifier: a tiny model glances at the email and says job / application / not a job.

Usage (from sarasa/):
    python -m poller.classifier --selftest     # needs Ollama running
"""
import argparse
import json
from datetime import datetime, timezone

from poller import config, llm_client

C = config.cfg["classifier"]
MODEL = C["model"]
LABELS = tuple(C["labels"])
MIN_CONFIDENCE = C["min_confidence"]
BODY_CHARS = C["input_body_chars"]
ATTEMPTS = C["attempts"]
LOG_MAX_URLS = C["log_max_urls"]
LOG_FILE = config.path("classifier_log")

SYSTEM_PROMPT = llm_client.prompt("classifier")
INPUT_KEYS = ("from_name", "from_addr", "subject", "received_at", "body_text", "urls")


# "reason" comes first on purpose: the model justifies itself before committing to a label.
SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "label": {"type": "string", "enum": list(LABELS)},
        "confidence": {"type": "number"},
    },
    "required": ["reason", "label", "confidence"],
}


def build_user_message(email):
    body = (email.get("body_text") or "")[:BODY_CHARS]
    return (
        f"From: {email.get('from_name', '')} <{email.get('from_addr', '')}>\n"
        f"Subject: {email.get('subject', '')}\n"
        f"Received: {email.get('received_at', '')}\n"
        f"Links in email: {len(email.get('urls', []))}\n\n"
        f"Body:\n{body}"
    )


def _parse(raw):
    data = llm_client.parse_json(raw)
    if data.get("label") not in LABELS:
        raise ValueError(f"bad label: {data.get('label')!r}")
    try:
        conf = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
    except (TypeError, ValueError):
        conf = 0.0
    return {"label": data["label"], "confidence": conf, "reason": str(data.get("reason", ""))}


def classify(email):
    """Returns {label, confidence, reason, needs_review}. label may also be "unsure".

    Recall-first: a low-confidence "not_job" becomes "unsure" so it still flows
    downstream instead of being silently dropped.
    """
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_user_message(email)},
    ]
    result, last_err = None, None
    for _ in range(ATTEMPTS):
        llm_client.raw_input = {k: email[k] for k in INPUT_KEYS if k in email}
        raw = llm_client.chat(MODEL, messages, SCHEMA)   # ModelUnavailable propagates on purpose
        try:
            result = _parse(raw)
            break
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            last_err = e
    if result is None:
        return {"label": "unsure", "confidence": 0.0, "needs_review": True,
                "reason": f"unparseable model output ({last_err})"}

    if result["label"] == "not_job" and result["confidence"] < MIN_CONFIDENCE:
        result["label"] = "unsure"
    result["needs_review"] = result["confidence"] < MIN_CONFIDENCE
    return result


def is_job_related(result):
    return result["label"] != "not_job"


def log_result(email, result, path=LOG_FILE):
    """Append every verdict (including not_job). The live trainer reads this file later."""
    row = {
        "logged_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "id": email.get("id"),
        "from_name": email.get("from_name"), "from_addr": email.get("from_addr"),
        "subject": email.get("subject"), "received_at": email.get("received_at"),
        "body_text": (email.get("body_text") or "")[:BODY_CHARS],
        "urls": email.get("urls", [])[:LOG_MAX_URLS],
        "label": result["label"], "confidence": result["confidence"], "reason": result["reason"],
    }
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


# ---------- self-test (live model) ----------

def _mk(subject, from_name, from_addr, body):
    return {"id": "test", "subject": subject, "from_name": from_name, "from_addr": from_addr,
            "received_at": "2026-10-08T12:00:00+00:00", "body_text": body, "urls": []}


SELFTEST = [
    (_mk("Your application to Boeing was received", "Boeing Careers", "no-reply@boeing.com",
         "Thanks for applying to the Analytics Intern role. We'll be in touch."), "application_status"),
    (_mk("5 new jobs match your profile", "Handshake", "no-reply@joinhandshake.com",
         "Software Engineering Intern at Acme - apply by Nov 3. Data Analyst Co-op at Initech."), "job_posting"),
    (_mk("Quick chat about our SWE intern role?", "Dana Ortiz", "dana@startup.io",
         "Saw your GitHub. We have an open internship, would you like to talk this week?"), "job_posting"),
    (_mk("Interview invitation - Automation Engineer", "Asahi Kasei", "hr@asahi-kasei.com",
         "Please pick a time for your interview next week."), "application_status"),
    (_mk("Your Amazon order has shipped", "Amazon", "ship@amazon.com", "Arriving Thursday."), "not_job"),
    (_mk("CS 466 Problem Set 3 due Friday", "Canvas", "notifications@instructure.com",
         "Reminder: assignment due Friday at 11:59 PM."), "not_job"),
    (_mk("Career fair next week", "Career Center", "careers@illinois.edu",
         "Come to the Illini Union to meet employers. Resume tips inside."), "not_job"),
    (_mk("Undergraduate research assistant opening", "Dr. Patel", "patel@illinois.edu",
         "My lab is hiring an undergrad RA for spring. Reply with your CV by Oct 30."), "job_posting"),
]


def selftest():
    print(f"model={MODEL}")
    ok = 0
    for email, expected in SELFTEST:
        r = classify(email)
        hit = r["label"] == expected
        ok += hit
        print(f"{'OK  ' if hit else 'MISS'} expected={expected:<19} got={r['label']:<19} "
              f"conf={r['confidence']:.2f} | {email['subject'][:40]}")
    print(f"{ok}/{len(SELFTEST)} correct")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.parse_args()
    selftest()