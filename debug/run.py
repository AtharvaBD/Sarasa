"""Runs every debug/check_*.py and prints a summary.

    python debug/run.py              # all checks
    python debug/run.py jobdb        # just check_jobdb.py
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

wanted = sys.argv[1:]
scripts = sorted(HERE.glob("check_*.py"))
if wanted:
    scripts = [s for s in scripts if s.stem.removeprefix("check_") in wanted]
if not scripts:
    sys.exit("No matching check scripts found.")

results = {}
for s in scripts:
    r = subprocess.run([sys.executable, str(s)], cwd=ROOT)
    results[s.stem.removeprefix("check_")] = r.returncode == 0

print("=== Summary ===")
for name, ok in results.items():
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")
sys.exit(0 if all(results.values()) else 1)