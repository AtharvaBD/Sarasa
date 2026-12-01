# sarasa

Reads your Gmail, finds job opportunities with local LLMs (Ollama), follows links to the
real job description, and saves each job to a SQLite database. You can label the models'
guesses and fine-tune a separate model for each job. Gmail access is read-only.

## How it works

```
Gmail -> poller (one email at a time)
           |-- Social / Forums label? skip
           v
        classifier -> job_posting | application_status | not_job | unsure
           |              (only job_posting and unsure continue)
           v
        extractor  -> full job description? --yes--> save
           | no
           v
        link resolver (browser) -> page -> extractor again (max 2 hops) -> save

Training:  poller logs model calls -> live trainer (you label) -> LoRA training
           -> compare on test set -> switch only if the new model wins
```

## Layout

```
setup/              environment setup (setup.sh) and PASS/FAIL checklist (check.py)
poller/
  config.json       all settings
  config.py         loads settings, resolves paths
  gmailpoller.py    entry point: Gmail auth, fetching, cursor
  pipeline.py       classify -> extract -> save
  classifier.py     email labels and verdict log
  extractor.py      job fields, link following
  linkresolver.py   Playwright browser, finds the posting page
  llm_client.py     model calls and the call log
  jobdb.py          SQLite storage and small CLI
  progress.py       progress bar, stage timings, ETA
  prompts/          classifier.txt, extractor.txt, link_picker.txt
llm/
  setup.py          starts Ollama and downloads the configured models
  models/<role>/    spec.json: base model and training settings
  trainers/common/  data, labeling loop, training, export, switching
  trainers/<role>/  live.py (labeling) and train.py (model input, scoring)
debug/              offline checks
data/               database, logs, training data, adapters (gitignored)
systemdata/         credentials, token, browser profile (gitignored)
```

The roles are `email_classifier`, `job_extractor` and `link_resolver`.

## Setup

Requires Windows 10/11 with WSL2 (Ubuntu). Training needs an NVIDIA GPU, and the models
run much faster on one.

1. In PowerShell (admin): `wsl --install -d Ubuntu`, then reboot and create your Ubuntu user.
2. In Ubuntu, put the project in your Linux home folder (not under /mnt/c):
   `cp -r /mnt/c/Users/<you>/Desktop/Projects/Sarasa ~/sarasa && cd ~/sarasa`
3. Fix Windows line endings if needed: `sed -i 's/\r$//' setup/setup.sh`
4. Run the setup: `bash setup/setup.sh` (add `--train` for the Unsloth stack).
5. Put your Google OAuth client file at `systemdata/credentials.json`.
6. Activate and verify any time: `conda activate sarasa && python setup/check.py`

For training, also install the build tools used by model export:

```bash
sudo apt-get install -y build-essential cmake git libcurl4-openssl-dev
python -c "import unsloth"     # should finish without an error
```

## Running the poller

Run everything from `~/sarasa`. First make sure Ollama is up and the models are downloaded:

```bash
python -m llm.setup
```

On the first poller run, a Google sign-in URL is printed. Open it in your Windows browser.
For Handshake links, sign in once (needs WSLg):

```bash
python -m poller.linkresolver --login
```

Then:

```bash
python -m poller.gmailpoller --once --dry-run --limit 3   # test run
python -m poller.gmailpoller --once --backfill-days 14    # real run, then exit
python -m poller.gmailpoller                              # keep polling (every 120s)
```

| Flag | Effect |
|---|---|
| `--once` | poll one time and exit |
| `--dry-run` | saves no jobs, processed marks or cursor (still writes both model logs) |
| `--limit N` | handle at most N emails per cycle |
| `--backfill-days N` | how far back the first run looks (default 14) |
| `--interval N` | seconds between polls |
| `--quiet` | hide per-stage detail |

`ollama ps` during a run should show `100% GPU`. If it doesn't, lower `num_ctx`.

## Training

### 1. Collect
Run the poller. Each model call made for an email is logged with its raw input.
Calls logged without a raw input are ignored.

### 2. Label
```bash
python -m llm.trainers.email_classifier.live
python -m llm.trainers.job_extractor.live
python -m llm.trainers.link_resolver.live
```

| Key | Effect |
|---|---|
| Enter | accept the guess |
| `1` `2` `3` | classifier: set the label |
| `e` | extractor: edit the JSON in your editor |
| a number, or `n` | resolver: pick that link, or none |
| `v` / `s` / `q` | view all / skip / quit |

Every answer is saved immediately. `--limit N` labels at most N. `--fresh` guesses again
with the current model instead of showing the logged guess.

### 3. Train
```bash
python -m llm.trainers.email_classifier.train     # same pattern for the other roles
```
This trains a LoRA adapter on the role's labels, exports it to Ollama as
`sarasa-<role>:<time>`, and compares it with the current model on the test set.
Don't run the poller during training.

| Flag | Effect |
|---|---|
| `--force` | ignore the minimum example counts (still needs train and test examples) |
| `--no-switch` | compare but keep the current model |
| `--compare MODEL` | skip training and test an existing Ollama model (switches if it wins) |

| Role | Base model | Minimum train / test | Score | Extra rule to switch |
|---|---|---|---|---|
| email_classifier | Qwen2.5 1.5B | 100 / 20 | correct labels | must not let less job mail through |
| job_extractor | Qwen2.5 7B | 80 / 20 | field overlap | none |
| link_resolver | Qwen2.5 1.5B | 50 / 10 | correct picks | none |

The new model must score strictly higher. About 20% of emails form a fixed test set,
chosen by email id.

Roll back or choose a model by hand, then restart the poller:
```bash
python -m llm.trainers.common.switch email_classifier qwen2.5:7b-instruct
```

Files are in `data/training/<role>/`: `labels.jsonl`, `runs.jsonl` (comparison history)
and `runs/<time>/` (training data, adapter, Modelfile).

### Known limits
- A trained classifier will report about 0.9 confidence almost every time, so the
  low-confidence `unsure` fallback mostly stops working.
- Training the 7B on long inputs may run out of 8 GB. Lower `max_seq_length` in its
  spec; longer examples are skipped.
- Resolver examples appear only when the model has to pick a link, so they build up slowly.
- Model downloads and export can need tens of GB of disk.

### Adding a model type
1. Add a section to `config.json` with `"model"` as its first entry.
2. Add `poller/prompts/<name>.txt`, load it with `llm_client.prompt`, and set
   `llm_client.raw_input` before calling `llm_client.chat`.
3. Add `llm/models/<role>/spec.json` (`log_role` is the prompt name).
4. Add `llm/trainers/<role>/train.py` (`SCHEMA`, `messages`, `score`, `guard`) and
   `live.py` (`KEYS`, `order`, `show`, `correct`, `check`).
5. Run `python debug/check_llm.py`.

## Stages

### Poller
- The first run scans recent inbox mail, oldest first. Later runs fetch only mail added
  since the saved cursor. If Gmail has expired the cursor, it rescans recent mail.
- Each email is fetched, paused on (1s), handled, then marked processed.
- Rate limits are retried with increasing waits.
- The cursor advances only if nothing failed and `--limit` left nothing behind.
- A failed email is retried next cycle. If Ollama is unavailable, the cycle stops.

### Classifier
- Reads the sender, subject and first 1,500 characters of the body.
- A `not_job` below 0.6 confidence becomes `unsure`, so it isn't silently dropped.
- Unreadable model output also becomes `unsure`.
- Every verdict and its input is logged to `data/classifier_log.jsonl`.

### Extractor
- Pulls company, title, description, requirements, skills, deadline and more.
- Jobs without a company and title are dropped. Platform names (Handshake, LinkedIn, etc.)
  don't count as a company.
- A job is "full" if the model says so, or at least two of description, responsibilities
  and requirements/skills are filled in.
- Emails listing several jobs are always treated as partial, so each link is followed.
- If a link can't be resolved, the partial job is still saved.
- If no usable job is found, nothing is saved, but the email is still marked processed.

### Link resolver
- Rejects non-web, local/private-address and junk (unsubscribe, privacy, social) links.
- Returns the landing page if it has at least 400 characters.
- On a thinner page it tries, in order: a single "apply" / "view job" link, an
  "Apply externally" button, then the model's pick. Otherwise it keeps the thin page.
- Gives up on login pages (detected from the URL).

Test one link: `python -m poller.linkresolver "<url>" "Company Job Title"`

### Model calls
- Every call uses the same context size (`num_ctx`), so a model isn't reloaded for it.
- Truncation is turned off. An input that is too long fails with `InputTooLong`;
  raise `num_ctx` or lower the character limits.
- Calls made while the pipeline handles an email are logged to `data/llm_calls.jsonl`.
  Self-tests, single-link tests and model comparisons aren't logged.

## Database
Duplicates are rejected by company, title and link (tracking parameters removed).
To add a field, add it to `COLUMNS` in `jobdb.py`. To have the model fill it in, also add it
to `TEXT_FIELDS` or `LIST_FIELDS` in `extractor.py` (list fields also go in `LIST_FIELDS`
in `jobdb.py`) and describe it in `prompts/extractor.txt`.

```bash
python -m poller.jobdb list
python -m poller.jobdb count
python -m poller.jobdb export data/jobs.csv
python -m poller.jobdb applied <id> 1     # 0 to undo
```

## Configuration

Settings live in `poller/config.json`; training settings per role are in its `spec.json`.

| Section | Controls |
|---|---|
| `paths` | where private files go |
| `gmail`, `poller` | query, skipped labels, pacing, retries, interval, backfill |
| `model` | Ollama address, timeouts, temperature, `num_ctx` (12288), `log_calls` |
| `classifier` | model, confidence threshold, input size |
| `extractor` | model, size limits, hop limit |
| `resolver` | model, browser timeouts, link filters |
| `training` | test set percentage, editor |
| `db` | journal mode, tracking parameters |

All three roles start on `qwen2.5:7b-instruct`.

## Privacy

Keep `data/` and `systemdata/` gitignored. The logs and `data/training/` contain email
text, and trained adapters can memorize it. Trained models are also copied into Ollama's
own model store. The browser profile contains your signed-in sessions. Export CSVs
into `data/`.

## Testing

```bash
python debug/run.py                     # offline, no Gmail, Ollama or GPU needed
python -m poller.classifier --selftest  # needs Ollama
python -m poller.extractor --selftest   # needs Ollama
```

## Not done yet
- First GPU training and export run
- Storing the full/partial flag, and a command to re-extract partial jobs
- `reset.py`, background service, dashboard
- Optional: a small encoder for the classifier