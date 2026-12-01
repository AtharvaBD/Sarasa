"""Gets Ollama running and downloads every model named in poller/config.json.

Usage (from sarasa/):
    python -m llm.setup
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse

from poller import config

M = config.cfg["model"]
BASE_URL = M["base_url"].rstrip("/")
START_TIMEOUT = M["start_timeout_seconds"]
LOG_FILE = config.path("ollama_log")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
ENV = {**os.environ, "OLLAMA_HOST": urlparse(BASE_URL).netloc}


def installed_models():
    """Names of the models Ollama already has, or None if the server isn't reachable."""
    try:
        with urllib.request.urlopen(BASE_URL + "/api/tags", timeout=5) as r:
            return {m["name"] for m in json.load(r)["models"]}
    except (OSError, ValueError, KeyError):
        return None


def wanted_models():
    """Every "model" entry in any config section, so new roles are picked up automatically."""
    names = {s["model"] for s in config.cfg.values()
             if isinstance(s, dict) and isinstance(s.get("model"), str)}
    return sorted(n if ":" in n else f"{n}:latest" for n in names)


def start_server():
    """Start `ollama serve` in the background and wait until it answers."""
    if urlparse(BASE_URL).hostname not in LOCAL_HOSTS:
        sys.exit(f"Can't reach the remote Ollama server at {BASE_URL}.")
    print("Starting Ollama...")
    with open(LOG_FILE, "a") as log:
        proc = subprocess.Popen(["ollama", "serve"], stdout=log, stderr=subprocess.STDOUT,
                                env=ENV, start_new_session=True)
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        models = installed_models()
        if models is not None:
            return models
        if proc.poll() is not None:   # it exited
            break
        time.sleep(1)
    sys.exit(f"Ollama didn't start. See {LOG_FILE}")


def main():
    if not shutil.which("ollama"):
        sys.exit("Ollama isn't installed. Run: bash setup/setup.sh")
    have = installed_models()
    if have is None:
        have = start_server()
    print(f"Ollama is running at {BASE_URL}")
    for name in wanted_models():
        if name not in have:
            print(f"Downloading {name}...")
            if subprocess.run(["ollama", "pull", name], env=ENV).returncode != 0:
                sys.exit(f"[FAIL] could not download {name}")
        print(f"[PASS] {name}")


if __name__ == "__main__":
    main()