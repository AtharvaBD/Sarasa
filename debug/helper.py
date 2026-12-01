"""Tiny shared test helper. Makes the project root importable and prints PASS/FAIL lines."""
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Checker:
    def __init__(self, title):
        self.title = title
        self.failed = 0
        self.passed = 0
        print(f"--- {title} ---")

    def run(self, name, fn):
        """fn should raise (e.g. via assert) on failure."""
        try:
            fn()
            self.passed += 1
            print(f"[PASS] {name}")
        except Exception as e:
            self.failed += 1
            print(f"[FAIL] {name}: {type(e).__name__}: {e}")
            tb = traceback.format_exc().strip().splitlines()
            print("       " + "\n       ".join(tb[-4:]))

    def finish(self):
        print(f"{self.passed} passed, {self.failed} failed\n")
        sys.exit(1 if self.failed else 0)