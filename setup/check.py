"""Checks that the Sarasa environment is ready. Run inside the conda env:
    python setup/check.py
"""
import importlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_NAME = "sarasa"
statuses = []


def rec(status, name, detail=""):
    statuses.append(status)
    print(f"[{status:<4}] {name}" + (f"  -  {detail}" if detail else ""))


def can_import(mod):
    try:
        importlib.import_module(mod)
        return True
    except Exception:
        return False


# ---------- environment ----------
in_wsl = "microsoft" in platform.uname().release.lower()
rec("PASS" if in_wsl else "WARN", "Running inside WSL/Linux",
    "" if in_wsl else "this project is designed for Ubuntu on WSL2")

if str(ROOT).startswith("/mnt/"):
    rec("WARN", "Project location",
        "it's on the Windows drive (/mnt/...); move it to ~/sarasa, SQLite WAL is unreliable there")
else:
    rec("PASS", "Project location", str(ROOT))

v = sys.version_info
rec("PASS" if v >= (3, 10) else "FAIL", "Python version", f"{v.major}.{v.minor}.{v.micro}")

env = os.environ.get("CONDA_DEFAULT_ENV")
rec("PASS" if env == ENV_NAME else "WARN", "Conda environment",
    f"active: {env}" if env == ENV_NAME else f"active env is '{env}', expected '{ENV_NAME}' (conda activate {ENV_NAME})")

# ---------- packages ----------
for label, mod in [("httpx", "httpx"), ("beautifulsoup4", "bs4"),
                   ("google-api-python-client", "googleapiclient"),
                   ("google-auth-oauthlib", "google_auth_oauthlib"),
                   ("google-auth (oauth2)", "google.oauth2.credentials"),
                   ("playwright", "playwright.sync_api")]:
    rec("PASS" if can_import(mod) else "FAIL", f"Package: {label}")

# ---------- folders, gitignore ----------
for d in ["poller", "llm/trainers", "llm/models", "systemdata", "data"]:
    rec("PASS" if (ROOT / d).is_dir() else "FAIL", f"Folder: {d}/")

gi = ROOT / ".gitignore"
ignored = {l.strip().strip("/") for l in gi.read_text().splitlines()} if gi.exists() else set()
for entry in ["systemdata/", "data/"]:
    rec("PASS" if entry.strip("/") in ignored else "FAIL", f".gitignore has {entry}")

# ---------- config ----------
cfg = None
cfg_path = ROOT / "poller" / "config.json"
if cfg_path.exists():
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        rec("PASS", "poller/config.json", "valid JSON")
    except json.JSONDecodeError as e:
        rec("FAIL", "poller/config.json", f"invalid JSON: {e}")
else:
    rec("WARN", "poller/config.json", "not created yet")

# ---------- Gmail credentials ----------
cred = ROOT / "systemdata" / "credentials.json"
rec("PASS" if cred.exists() else "FAIL", "systemdata/credentials.json",
    "" if cred.exists() else "download the OAuth client file from Google Cloud and save it here")
tok = ROOT / "systemdata" / "token.json"
rec("PASS" if tok.exists() else "INFO", "systemdata/token.json",
    "" if tok.exists() else "created automatically on the first Gmail login")

# ---------- GPU ----------
if shutil.which("nvidia-smi"):
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=15).stdout.strip()
        rec("PASS", "NVIDIA GPU", out or "detected")
    except Exception as e:
        rec("WARN", "NVIDIA GPU", f"nvidia-smi failed: {e}")
else:
    rec("WARN", "NVIDIA GPU", "not visible; fine for running models slowly, but LoRA training needs one")

rec("PASS" if can_import("unsloth") else "INFO", "Unsloth (training)",
    "" if can_import("unsloth") else "not installed; run: bash setup/setup.sh --train when you want to train")

# ---------- Playwright browser ----------
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        exe = p.chromium.executable_path
    rec("PASS" if Path(exe).exists() else "FAIL", "Playwright Chromium",
        "" if Path(exe).exists() else "run: playwright install chromium")
except Exception as e:
    rec("FAIL", "Playwright Chromium", str(e)[:100])

#