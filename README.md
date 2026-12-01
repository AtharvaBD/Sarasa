# sarasa

Reads your Gmail, finds job opportunities with local LLMs (Ollama), follows links to the
real job description, and saves each job to a SQLite database. Gmail access is read-only.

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
```

## Layout

```
setup/            environment setup (setup.sh) and PASS/FAIL checklist (check.py)
poller/
  config.json     all settings
  config.py       loads settings, resolves paths
  gmailpoller.py  entry point: Gmail auth, fetching, cursor
  pipeline.py     classify -> extract -> save
  classifier.py   email labels and verdict log
  extractor.py    job fields, link following
  linkresolver.py Playwright browser, finds the posting page
  llm_client.py   the only code that calls Ollama
  jobdb.py        SQLite storage and small CLI
  progress.py     progress bar, stage timings, ETA
  prompts/        classifier.txt, extractor.txt, link_picker.txt
debug/            offline checks
data/             database, state, logs (gitignored)
systemdata/       credentials, token, browser profile (gitignored)
```

## Setup

Requires Windows 10/11 with WSL2 (Ubuntu). An NVIDIA GPU is only needed for training.

1. In PowerShell (admin): `wsl --install -d Ubuntu`, then reboot and create your Ubuntu user.
2. In Ubuntu, put the project in your Linux home folder (not under /mnt/c):
   `cp -r /mnt/c/Users/<you>/Desktop/Projects/Sarasa ~/sarasa && cd ~/sarasa`
3. Fix Windows line endings if needed: `sed -i 's/\r$//' setup/setup.sh`
4. Run the setup: `bash setup/setup.sh` (add `--train` for the Unsloth stack).
5. Put your Google OAuth client file at `systemdata/credentials.json`.
6. Activate and verify any time: `conda activate sarasa && python setup/check.py`

## Running

Run everything from `~/sarasa`, with Ollama running.

On the first run, a Google sign-in URL is printed. Open it in your Windows browser.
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
| `--dry-run` | saves no jobs, processed marks or cursor (still appends to the classifier log) |
| `--limit N` | handle at most N emails per cycle |
| `--backfill-days N` | how far back the first run looks (default 14) |
| `--interval N` | seconds between polls |
| `--quiet` | hide per-stage detail |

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
- Every verdict and its input is logged to `data/classifier_log.jsonl` (future training data).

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

### Database
Duplicates are rejected by company, title and link (tracking parameters removed).
To add a field, add it to `COLUMNS` in `jobdb.py`. To have the model fill it in, also add it
to `TEXT_FIELDS` or `LIST_FIELDS` in `extractor.py` (list fields also go in `LIST_FIELDS`
in `jobdb.py`) and describe it in `prompts/extractor.txt`.

```bash
python -m poller.jobdb list
python -m poller.jobdb count
python -m poller.jobdb export out.csv
python -m poller.jobdb applied <id> 1     # 0 to undo
```

## Configuration

Settings live in `poller/config.json`.

| Section | Controls |
|---|---|
| `paths` | where private files go |
| `gmail`, `poller` | query, skipped labels, pacing, retries, interval, backfill |
| `model` | Ollama address, timeout, temperature |
| `classifier` | model (`qwen2.5:3b-instruct`), confidence threshold, input size |
| `extractor` | model (`qwen2.5:7b-instruct`), size limits, hop limit |
| `resolver` | model (`qwen2.5:7b-instruct`), browser timeouts, link filters |
| `db` | journal mode, tracking parameters |

## Privacy

`data/` and `systemdata/` are gitignored and hold all private files. The browser profile
contains your signed-in sessions. Export CSVs into `data/`, since they hold job and
recruiter details.

## Testing

```bash
python debug/run.py                     # offline, no Gmail or Ollama needed
python -m poller.classifier --selftest  # needs Ollama
python -m poller.extractor --selftest   # needs Ollama
```

## Not built yet
- `llm/`: setup script, live and LoRA trainers, model specs
- Logging of extractor and link resolver model calls (needed to train them)
- Storing the full/partial flag, and a command to re-extract partial jobs
- `reset.py`, background service, dashboard