"""Points a role at an Ollama model by editing poller/config.json. Also how you roll back.

Usage (from sarasa/):
    python -m llm.trainers.common.switch <role> <model>
"""
import json
import re
import shutil
import sys

from poller import config
from llm.trainers.common import data

CONFIG = config.ROOT / "poller" / "config.json"


def set_model(section, model):
    text = CONFIG.read_text(encoding="utf-8")
    pattern = r'("%s"\s*:\s*\{[^{}]*?"model"\s*:\s*")[^"]*(")' % re.escape(section)
    new, n = re.subn(pattern, lambda m: m[1] + model + m[2], text, count=1)
    if n != 1:
        raise ValueError(f'no "model" entry found in section "{section}"')
    json.loads(new)   # never write a broken config
    data.TRAIN_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy(CONFIG, data.TRAIN_DIR / "config.backup.json")
    CONFIG.write_text(new, encoding="utf-8")
    config.cfg[section]["model"] = model


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    set_model(data.spec(sys.argv[1])["config_section"], sys.argv[2])
    print(f"{sys.argv[1]} now uses {sys.argv[2]}. Restart the poller to apply it.")