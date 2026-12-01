"""The labeling loop: shows the model's guess, you accept or correct it. Saves every answer."""
import argparse
import json
import os
import shlex
import subprocess

from poller import config, progress
from llm.trainers.common import data


def show(text):
    """Print email or page text with terminal control characters removed."""
    print("".join(c for c in str(text) if c.isprintable() or c in "\n\t"))


def edit_json(start, check):
    """Open `start` in your editor until it passes check(). Returns None if you give up."""
    data.TRAIN_DIR.mkdir(parents=True, exist_ok=True)
    path = data.TRAIN_DIR / "_edit.json"   # stays inside data/: it holds email text
    path.write_text(json.dumps(start, indent=2, ensure_ascii=False), encoding="utf-8")
    editor = shlex.split(os.environ.get("EDITOR") or config.cfg["training"]["editor"])
    try:
        while True:
            subprocess.run(editor + [str(path)], check=False)
            try:
                return check(json.loads(path.read_text(encoding="utf-8")))
            except ValueError as e:
                if input(f"Not valid: {e}\nEnter to edit again, s to give up: ").strip() == "s":
                    return None
    finally:
        path.unlink(missing_ok=True)


def _label_one(role, task, example):
    """Returns False when you quit."""
    while True:
        key = input(f"[Enter=accept  {task.KEYS}  v=view all  s=skip  q=quit] ").strip().lower()
        if key == "q":
            return False
        if key == "s":
            return True
        if key == "v":
            show(task.messages(example["input"])[-1]["content"])
            continue
        answer = (example["guess"] if key == ""
                  else task.correct(key, example["input"], example["guess"]))
        if answer is None:
            print("Nothing saved. Try another key.")
            continue
        try:
            answer = task.check(answer, example["input"])
        except ValueError as e:
            print(f"Can't save that: {e}")
            continue
        data.save_label(role, example, answer)
        return True


def run(role, task, argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="guess again with the current model")
    ap.add_argument("--limit", type=int, help="label at most N")
    args = ap.parse_args(argv)
    progress.set_verbose(False)
    sp = data.spec(role)
    done = {r["id"] for r in data.labels(role)}
    todo = task.order([e for e in data.logged_examples(sp) if e["id"] not in done])
    print(f"{role}: {len(todo)} to label, {len(done)} already labeled")
    todo = todo[:args.limit]
    try:
        for n, example in enumerate(todo, 1):
            if args.fresh:
                model = config.cfg[sp["config_section"]]["model"]
                example["guess"] = data.predict(model, task, example["input"])
            print(f"\n{'=' * 60}\n{n}/{len(todo)}")
            task.show(example["input"], example["guess"])
            if not _label_one(role, task, example):
                break
    except (KeyboardInterrupt, EOFError):
        print()
    train, test = data.split(data.labels(role))
    print(f"Labeled so far: {len(train)} train, {len(test)} test "
          f"(training needs {sp['min_train']} and {sp['min_test']})")