"""Clear a job's resume fields in the database.

Usage (from the project root):
    python website/clearresume.py JOB_ID
"""
import contextlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from poller import jobdb  # noqa: E402

if __name__ == "__main__":
    try:
        with contextlib.redirect_stdout(sys.stderr):
            jobdb.init_db()
            jobdb.clear_resume(int(sys.argv[1]))
        result = {"ok": True}
    except Exception as exc:
        result = {"ok": False, "reason": str(exc)}
    print(json.dumps(result))
    sys.exit(0 if result["ok"] else 1)