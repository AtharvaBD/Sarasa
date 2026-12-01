#!/usr/bin/env bash
# Builds the whole Sarasa environment inside Ubuntu (WSL2). Safe to re-run.
#   bash setup/setup.sh              # core environment + Ollama + models from config.json
#   bash setup/setup.sh --train      # also install the training stack (NVIDIA GPU needed)
#   bash setup/setup.sh --no-models  # skip pulling Ollama models
set -uo pipefail
cd "$(dirname "$0")/.."   # project root (sarasa/)

ENV_NAME=sarasa
PY_VER=3.11
TRAIN=0
MODELS=1
for a in "$@"; do
  case "$a" in --train) TRAIN=1 ;; --no-models) MODELS=0 ;; esac
done

say() { printf '\n== %s\n' "$*"; }

say "System packages"
sudo apt-get update -y
sudo apt-get install -y curl ca-certificates zstd build-essential git

say "Project folders"
mkdir -p poller llm/trainers llm/models systemdata data
touch poller/__init__.py llm/__init__.py llm/trainers/__init__.py llm/models/__init__.py
touch .gitignore
for line in "systemdata/" "data/" "__pycache__/" "*.pyc"; do
  grep -qxF "$line" .gitignore || echo "$line" >> .gitignore
done

say "Conda"
if ! command -v conda >/dev/null 2>&1; then
  if [ ! -x "$HOME/miniconda3/bin/conda" ]; then
    curl -fsSL https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh -o /tmp/miniconda.sh
    bash /tmp/miniconda.sh -b -p "$HOME/miniconda3"
  fi
  export PATH="$HOME/miniconda3/bin:$PATH"
fi
eval "$(conda shell.bash hook)"
conda tos accept >/dev/null 2>&1 || true   # newer conda versions ask for this

say "Conda environment '$ENV_NAME' (Python $PY_VER)"
if ! conda env list | awk '{print $1}' | grep -qx "$ENV_NAME"; then
  conda create -y -n "$ENV_NAME" "python=$PY_VER"
fi
conda activate "$ENV_NAME"

say "Python packages"
pip install --upgrade pip
pip install -r setup/requirements.txt
if [ "$TRAIN" -eq 1 ]; then
  pip install -r setup/requirements-train.txt
fi

say "Playwright browser"
playwright install chromium
sudo "$(which playwright)" install-deps chromium

say "Ollama"
if ! command -v ollama >/dev/null 2>&1; then
  curl -fsSL https://ollama.com/install.sh | sh
fi
if ! curl -s http://localhost:11434 >/dev/null 2>&1; then
  echo "Starting ollama serve in the background..."
  nohup ollama serve > data/ollama.log 2>&1 &
  sleep 5
fi

if [ "$MODELS" -eq 1 ] && [ -f poller/config.json ]; then
  say "Pulling models listed in poller/config.json"
  mapfile -t MODEL_LIST < <(python - <<'EOF'
import json
c = json.load(open("poller/config.json"))
print("\n".join(sorted({c[k]["model"] for k in ("classifier", "extractor", "resolver")})))
EOF
)
  for m in "${MODEL_LIST[@]}"; do
    echo "-> $m"
    ollama pull "$m"
  done
fi

say "Running the system check"
python setup/check.py