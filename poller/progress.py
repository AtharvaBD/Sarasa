"""Timing and progress display: a progress line with ETA, per-stage timings, per-email totals."""
import time
from collections import defaultdict
from contextlib import contextmanager

VERBOSE = True
_email = {}
_totals = defaultdict(float)
_counts = defaultdict(int)
_email_times = []


def set_verbose(v):
    global VERBOSE
    VERBOSE = v


def note(msg):
    """Under-the-hood detail line (hidden with --quiet)."""
    if VERBOSE:
        print(f"      {msg}", flush=True)


@contextmanager
def stage(name):
    """Time one step of the current email."""
    if VERBOSE:
        print(f"   > {name} ...", flush=True)
    t = time.perf_counter()
    try:
        yield
    finally:
        dt = time.perf_counter() - t
        _email[name] = _email.get(name, 0.0) + dt
        _totals[name] += dt
        _counts[name] += 1
        if VERBOSE:
            print(f"   < {name}: {dt:.1f}s", flush=True)


@contextmanager
def email():
    """Wrap one email's whole handling; prints its total and a per-stage breakdown."""
    _email.clear()
    t = time.perf_counter()
    try:
        yield
    finally:
        dt = time.perf_counter() - t
        _email_times.append(dt)
        parts = " | ".join(f"{k} {v:.1f}s" for k, v in _email.items())
        print(f"   = {dt:.1f}s total" + (f"  ({parts})" if parts else ""), flush=True)


def _fmt(sec):
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


class Bar:
    def __init__(self, total, width=24):
        self.total, self.width, self.start = total, width, time.perf_counter()

    def show(self, n, label=""):
        """Print the bar line for email n (1-based), before it starts."""
        done = n - 1
        frac = done / self.total if self.total else 1
        filled = int(self.width * frac)
        elapsed = time.perf_counter() - self.start
        eta = ""
        if done and _email_times:
            avg = sum(_email_times) / len(_email_times)
            eta = f" | ETA {_fmt(avg * (self.total - done))}"
        print(f"\n[{'#' * filled}{'-' * (self.width - filled)}] {n}/{self.total} "
              f"{frac:.0%} | elapsed {_fmt(elapsed)}{eta}\n{label}", flush=True)


def summary():
    if not _counts:
        return
    print("Average time per stage:")
    for k in _totals:
        print(f"   {k:<22} {_totals[k] / _counts[k]:.1f}s  (x{_counts[k]})")
    if _email_times:
        print(f"   {'whole email':<22} {sum(_email_times) / len(_email_times):.1f}s  (x{len(_email_times)})")