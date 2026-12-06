"""Saved site logins, kept in systemdata/logins.json (plain text, chmod 600, keep it out of git).

    python -m applier.logins add        # asks for the site, username and password
    python -m applier.logins list
    python -m applier.logins remove SITE
Use the site's exact host, e.g. schneider.wd1.myworkdayjobs.com (Workday accounts are per company).
"""
import getpass
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

FILE = Path(__file__).resolve().parent.parent / "systemdata" / "logins.json"


def host(url):
    h = (urlparse(url if "//" in url else "//" + url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def load():
    try:
        return json.loads(FILE.read_text())
    except Exception:
        return {}


def save(data):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(FILE, 0o600)


def lookup(url):
    """Exact host first, then parent domains (but never a bare TLD)."""
    parts = host(url).split(".")
    data = load()
    for i in range(len(parts) - 1):
        key = ".".join(parts[i:])
        if key in data:
            return data[key]
    return None


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    data = load()
    if cmd == "add":
        site = host(input("Site host: ").strip())
        user = input("Username or email: ").strip()
        pw = getpass.getpass("Password (hidden): ")
        if site and user and pw:
            data[site] = {"username": user, "password": pw}
            save(data)
            print(f"saved login for {site}")
    elif cmd == "remove" and len(sys.argv) > 2:
        data.pop(host(sys.argv[2]), None)
        save(data)
    else:
        for k, v in data.items():
            print(f"{k}  ({v['username']})")