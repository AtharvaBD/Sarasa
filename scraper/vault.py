"""Private storage for the scraper: logins, which way each site was handled (login/create/google),
browser sessions, and what it learned about each company. Lives in systemdata/ (git-ignore it)."""
import json
import os
import re
import secrets
import string
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
DIR = Path(os.environ.get("SCRAPER_SYSTEMDATA", ROOT / "systemdata"))
VAULT = DIR / "scraper_vault.json"
MEMORY = DIR / "scraper_memory.json"
SESSIONS = DIR / "scraper_sessions"


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def site_key(url):
    host = urlparse(url).hostname or url
    return host[4:] if host.startswith("www.") else host


def get_site(key):
    return _read(VAULT, {}).get("sites", {}).get(key)


def set_site(key, **fields):
    data = _read(VAULT, {})
    site = data.setdefault("sites", {}).setdefault(key, {})
    site.update(fields)
    site["updated"] = int(time.time())
    _write(VAULT, data)
    return site


def profile():
    return _read(VAULT, {}).get("profile", {})


def set_profile(**fields):
    data = _read(VAULT, {})
    data.setdefault("profile", {}).update(fields)
    _write(VAULT, data)


def recall(company):
    return _read(MEMORY, {}).get(company, {})


def remember(company, **fields):
    data = _read(MEMORY, {})
    data.setdefault(company, {}).update(fields)
    _write(MEMORY, data)


def session_path(company):
    SESSIONS.mkdir(parents=True, exist_ok=True)
    return SESSIONS / (re.sub(r"[^a-z0-9]+", "_", company.lower()).strip("_") + ".json")


def new_password(n=18):
    pools = [string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%&*"]
    chars = [secrets.choice(p) for p in pools] + [secrets.choice("".join(pools)) for _ in range(n - 4)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)