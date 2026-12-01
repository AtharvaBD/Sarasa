"""Checks gmailpoller parsing and skip logic offline (no Gmail login needed)."""
import base64

from helper import Checker

c = Checker("gmailpoller")


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode()


HTML = '<html><head><title>x</title></head><body><p>Apply now</p><a href="https://acme.com/j/1">Apply</a></body></html>'
MSG = {
    "id": "m1", "threadId": "t1", "internalDate": "1790000000000", "labelIds": ["INBOX"],
    "payload": {
        "headers": [{"name": "From", "value": "Acme Careers <Jobs@Acme.com>"},
                    {"name": "Subject", "value": "SWE Intern"}],
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": b64("Apply at https://acme.com/j/2.")}},
            {"mimeType": "text/html", "body": {"data": b64(HTML)}},
        ],
    },
}


def t_import():
    global gp
    from poller import gmailpoller as gp


def t_fields():
    e = gp.parse_message(MSG)
    assert e["id"] == "m1" and e["thread_id"] == "t1"
    assert e["from_name"] == "Acme Careers" and e["from_addr"] == "jobs@acme.com"
    assert e["subject"] == "SWE Intern" and e["received_at"].startswith("20")


def t_links():
    urls = [l["url"] for l in gp.parse_message(MSG)["urls"]]
    assert "https://acme.com/j/1" in urls, urls
    assert "https://acme.com/j/2" in urls, f"trailing '.' not stripped: {urls}"


def t_body():
    assert "Apply at https://acme.com/j/2" in gp.parse_message(MSG)["body_text"]


def t_skip():
    assert gp.skip_reason({"labels": ["INBOX", "CATEGORY_SOCIAL"]}) == "CATEGORY_SOCIAL"
    assert gp.skip_reason({"labels": ["INBOX"]}) is None


def t_html_only():
    msg = {"id": "m2", "payload": {"headers": [], "mimeType": "text/html",
                                   "body": {"data": b64(HTML)}}}
    e = gp.parse_message(msg)
    assert "Apply now" in e["body_text"] and e["urls"][0]["url"] == "https://acme.com/j/1"


for name, fn in [("gmailpoller imports", t_import), ("headers parsed", t_fields),
                 ("links found and cleaned", t_links), ("plain text preferred", t_body),
                 ("social/forums skipped", t_skip), ("html-only email works", t_html_only)]:
    c.run(name, fn)
c.finish()