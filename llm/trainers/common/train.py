"""Trains a role's model, then switches to it only if it beats the current one on the test set."""
import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime

from poller import config, llm_client, progress
from llm.setup import ENV
from llm.trainers.common import data, switch


def _ollama(*args):
    return subprocess.run(["ollama", *args], env=ENV, check=True,
                          capture_output=True, text=True).stdout


def unload_ollama():
    """Free the GPU before training."""
    for line in _ollama("ps").splitlines()[1:]:
        if line.strip():
            _ollama("stop", line.split()[0])


def create_model(tag, gguf, template_from, run_dir):
    """Register a GGUF with Ollama, reusing the chat template of an installed model."""
    base = _ollama("show", "--modelfile", template_from)
    kept = [l for l in base.splitlines() if not l.startswith(("FROM ", "ADAPTER "))]
    modelfile = run_dir / "Modelfile"
    modelfile.write_text("\n".join([f"FROM {gguf.resolve()}", *kept]) + "\n", encoding="utf-8")
    _ollama("create", tag, "-f", str(modelfile))


def evaluate(model, task, test):
    """(mean score, mean guard or None)."""
    scores, guards = [], []
    for n, ex in enumerate(test, 1):
        print(f"\r   {model}: {n}/{len(test)}", end="", flush=True)
        pred = data.predict(model, task, ex["input"]) or {}
        scores.append(task.score(pred, ex["answer"]))
        g = task.guard(pred, ex["answer"])
        if g is not None:
            guards.append(g)
    print()
    return sum(scores) / len(scores), (sum(guards) / len(guards) if guards else None)


def better(new, old):
    """Strictly higher score, and the guard (if the role has one) not worse."""
    return new[0] > old[0] and (new[1] is None or old[1] is None or new[1] >= old[1])


def compare(role, task, test, new_model, may_switch):
    section = data.spec(role)["config_section"]
    old_model = config.cfg[section]["model"]
    progress.set_verbose(False)
    old, new = evaluate(old_model, task, test), evaluate(new_model, task, test)
    for name, (score, guard) in ((old_model, old), (new_model, new)):
        extra = "" if guard is None else f"  guard {guard:.3f}"
        print(f"   {name:<40} score {score:.3f}{extra}")
    switched = may_switch and better(new, old)
    if switched:
        switch.set_model(section, new_model)
        print(f"Switched to {new_model}. To undo:\n"
              f"   python -m llm.trainers.common.switch {role} {old_model}")
    else:
        print(f"Kept {old_model}.")
    data.append_jsonl(data.role_dir(role) / "runs.jsonl", {
        "at": datetime.now().isoformat(timespec="seconds"), "test_size": len(test),
        "old": old_model, "old_scores": old, "new": new_model, "new_scores": new,
        "switched": switched})


def run(role, task, argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="ignore the minimum example counts")
    ap.add_argument("--no-switch", action="store_true", help="compare but keep the current model")
    ap.add_argument("--compare", metavar="MODEL", help="skip training, just test this Ollama model")
    args = ap.parse_args(argv)
    sp = data.spec(role)
    train, test = data.split(data.labels(role))
    print(f"{role}: {len(train)} train, {len(test)} test examples")
    if not test or (not train and not args.compare):
        sys.exit("Not enough labeled data. Run this role's live trainer first.")

    try:
        if args.compare:
            return compare(role, task, test, args.compare, not args.no_switch)
        if (len(train) < sp["min_train"] or len(test) < sp["min_test"]) and not args.force:
            sys.exit(f"Need {sp['min_train']} train and {sp['min_test']} test examples "
                     "(--force to train anyway).")

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir = data.role_dir(role) / "runs" / stamp
        run_dir.mkdir(parents=True)
        (run_dir / "spec.json").write_text(json.dumps(sp, indent=2), encoding="utf-8")
        for ex in train:
            answer = {"role": "assistant", "content": json.dumps(ex["answer"], ensure_ascii=False)}
            data.append_jsonl(run_dir / "train.jsonl",
                              {"messages": task.messages(ex["input"]) + [answer]})

        unload_ollama()
        print("Training. Don't run the poller until this finishes.")
        step = subprocess.run([sys.executable, "-m", "llm.trainers.common.lora", str(run_dir)],
                              cwd=config.ROOT)
        if step.returncode:
            sys.exit(f"Training or export failed (see above). Files are in {run_dir}")
        found = [p for p in run_dir.rglob("*.gguf")
                 if sp["quantization"].lower() in p.name.lower()]
        if not found:
            sys.exit(f"No GGUF file was exported in {run_dir}")

        tag = f"sarasa-{role}:{stamp}"
        create_model(tag, found[0], sp["template_from"], run_dir)
        for d in run_dir.glob("merged*"):   # Ollama has its own copy; the adapter is kept
            shutil.rmtree(d)
        compare(role, task, test, tag, not args.no_switch)
    except subprocess.CalledProcessError as e:
        sys.exit(f"Ollama command failed: {' '.join(map(str, e.cmd))}\n{e.stderr}")
    except llm_client.ModelUnavailable as e:
        sys.exit(f"Ollama problem: {e}\nStart it with: python -m llm.setup")