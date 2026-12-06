# sarasa

Reads your Gmail, finds job opportunities with local LLMs (Ollama), follows links to the
real job description, and saves each job to a SQLite database. You can label the models'
guesses and fine-tune a separate model for each job. Gmail access is read-only.

A second tool, `resumegenerator`, turns each saved job into a tailored one-page resume PDF
from your own master profile, and writes a cover letter when the posting asks for one.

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
                                                                            |
                                                                            v
                                                       ranker -> 1-5 rank saved with the job

Training:  poller logs model calls -> live trainer (you label) -> LoRA training
           -> compare on test set -> switch only if the new model wins

Resumes:   jobs table -> validity check -> resume_writer model (JSON answer)
           -> guard (warnings) -> assemble (profile facts only) -> fill the page
           -> resume PDF (+ cover letter PDF) and .json / .md for the website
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
  ranker.py         ranks each job 1-5 against your profile (embeddings, no text generated)
llm/
  setup.py          starts Ollama and downloads the configured models
  models/<role>/    spec.json: base model and training settings
  trainers/common/  data, labeling loop, training, export, switching
  trainers/<role>/  live.py (labeling) and train.py (model input, scoring)
resumegenerator/
  generator.py      entry point: picks jobs, generates, prints progress
  core.py           model input, model call, checks, assembling, saving files
  jobs.py           reads jobs through poller.jobdb, decides which deserve a resume
  pdf.py            draws the one-page resume and the cover letter (reportlab)
  prompts/          resume_writer.txt
debug/              offline checks
data/               database, logs, training data, adapters, resumes (gitignored)
systemdata/         credentials, token, browser profile, profile.json (gitignored)
output_resume/      finished resume and cover letter PDFs (gitignore this too)
```

The roles are `email_classifier`, `job_extractor`, `link_resolver` and `resume_writer`.
The first three work on emails. `resume_writer` works on jobs already in the database and has
its own entry point (see "Making resumes"). Its trainer files live in
`llm/trainers/resume_writer/` and build the model input with `core.messages`, so generating,
labeling and training all see the same prompt.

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

### Adding a job manually from a URL

Sarasa also supports manually adding individual job postings without waiting for Gmail polling.

```bash
python website/addlink.py "JOB_POSTING_URL"
```

The link adder:
- Retrieves the job posting from its URL.
- Supports Workable job boards through their public job-data API, avoiding issues with JavaScript-rendered pages.
- Falls back to ordinary HTML fetching and Playwright browser rendering when necessary.
- Uses the existing `email_classifier` model to categorize the posting.
- Uses the existing `job_extractor` model to extract job details, skills, responsibilities, and requirements.
- Validates the extracted job and checks for duplicates before saving it to the SQLite database.
- Returns a JSON result indicating whether the job was saved and whether it is ready for resume generation.

Manual URL submissions use the same configured classifier and extractor as Gmail submissions. They do not require separate models.

Example:

```bash
python website/addlink.py "https://apply.workable.com/company/j/JOB_ID"
```

The command prints one JSON line indicating success or failure.


## Making resumes

`resumegenerator` reads the jobs the poller saved and writes one resume per job. It never
talks to Gmail, so it can run any time Ollama is up.

   `interests` is also read by the ranker: write short, specific phrases such as
   "robotics" or "brain-computer interfaces".

### Setup
1. Create `systemdata/profile.json` from your resume. This is the only source of facts the
   model may use:

   ```json
   {
     "name": "Your Name",
     "contact": {"email": "you@example.com", "phone": "...", "site": "..."},
     "interests": ["..."],
     "skills": [{"category": "Languages", "items": ["Python", "C"]}],
     "education": [{"school": "University", "lines": ["B.S. in ..., 2027", "GPA ..."]}],
     "experience": [{"company": "Lab or employer", "title": "Role", "dates": "Jan 2025 - Present",
                     "bullets": ["Built ...", "Analyzed ..."]}],
     "projects": [{"name": "Project", "bullets": ["Built ..."]}],
     "certifications": ["..."],
     "awards": ["..."]
   }
   ```

   `contact` values are joined with ` | ` into the header line. Education, certifications and
   awards are copied as they are. The model only tailors the summary, skills, experience and
   projects. If a role's `dates` end in "Present", its bullets stay in present tense.
2. Add a `resume_writer` section to `poller/config.json` (the generator exits with a message
   if `model` is missing):

   ```json
   "resume_writer": {"model": "<ollama model name>", "min_chars": 400, "max_job_chars": 6000}
   ```
3. Install the PDF library: `pip install reportlab`.
4. Make sure Ollama is up: `python -m llm.setup`.

### Running

```bash
python -m resumegenerator.generator --auto --limit 5   # every valid job without a resume yet
python -m resumegenerator.generator --job 42           # one job, skips the validity check
python -m resumegenerator.generator --job 42 --dry-run # print the resume, save nothing
```

Use exactly one of `--auto` or `--job`.

| Flag | Effect |
|---|---|
| `--auto` | go through all jobs that pass the validity check and have no `data/resumes/<id>.json` yet |
| `--job ID` | generate for this job id, even if it would fail the check |
| `--limit N` | with `--auto`: at most N jobs |
| `--force` | with `--auto`: redo jobs that already have a resume |
| `--dry-run` | print the resume as markdown; saves no files and logs no model call |

A job passes the validity check when it has a real company (not Handshake, LinkedIn, Indeed,
Glassdoor or ZipRecruiter) and a title, at least two of description / responsibilities /
requirements-or-skills, and at least `min_chars` characters of text between them.
`python -m resumegenerator.jobs` prints every job as JSON with `_eligible` and `_reason`
fields (the website uses this).

If Ollama is unavailable the run stops with a hint. A job whose input is too long or whose
answer is unusable is reported as failed and the run moves on. The exit code is 1 only when
`--job` was used and it failed.

### What you get
- `output_resume/<id>_<company>_<title>.pdf`: the one-page resume. A rerun replaces the old files.
- `output_resume/<id>_<company>_<title>_cover_letter.pdf`: only when the posting mentions a
  cover letter.
- `data/resumes/<id>.json` and `.md`: the same resume as data and markdown, plus the model name,
  time, warnings and `suggestions` (skills or projects the job wants that your profile lacks,
  and strengths worth highlighting). Suggestions are never put on the resume.

### How it stays truthful
The model answers in JSON and its answer is checked before anything is drawn:

- `guard` warns about employers or projects not in the profile, bullets that say something the
  profile entry does not, skills not in the profile, numbers not in the profile, and ongoing
  roles turned into past tense. Warnings are printed and saved in the JSON.
- `assemble` builds the final resume from your profile. Headings, titles and dates always come
  from the profile. Unknown entries, unsupported bullets and unknown skills are dropped (an
  entry with no supported bullets falls back to its profile bullets).
- Entries, bullets and skills are ordered by how many word stems they share with the posting.
  Skill categories that match nothing are dropped as long as at least two remain.
- `fill_page` then adds back profile entries and bullets the model left out, as long as the
  resume still fits on one page.
- `pdf.py` uses Arial (or Liberation Sans, or Helvetica if neither is installed) in the same
  layout as a normal resume, and shrinks the text down to 85% to stay on one page.

### Model calls and training
Each generation is appended to `data/llm_calls.jsonl` with `role: resume_writer` and
`email_id: job-<id>`, in the same format as the poller's calls, so the labeling tool can pick
them up. The system prompt is `resumegenerator/prompts/resume_writer.txt`; `/no_think` is added
to it, which is Qwen3's switch for skipping its reasoning step.

## Ranking jobs

`poller/ranker.py` gives every saved job a 1-5 fit rank (5 is best). It uses embeddings: a
small local model turns text into numbers that capture meaning, and closeness between two
texts is the score. It generates no text and needs no GPU.

Setup: `ollama pull nomic-embed-text`. Rank needs `systemdata/profile.json`.

```bash
python -m poller.ranker              # rank every job with no rank yet
python -m poller.ranker --all        # re-rank everything
python -m poller.ranker --job 42     # rank one job
python -m poller.ranker --scores     # print raw scores, save nothing (use this to calibrate)
python -m poller.jobdb list rank     # best rank first
```

How the score is built:
- Each skill group, role and project in the profile is embedded separately. The job's fit is the
  average of its best `top_k` matches (default 3).
- Each interest is embedded separately. The job gets the score of its best-matching interest, and
  the final score is `(1 - interest_weight) * fit + interest_weight * interest` (default 0.25).
  With no interests listed, only fit is used.
- Postings that are not internships or co-ops lose `fulltime_penalty` (default 0.08).
- Four `thresholds` turn the score into ranks 1-5. Embedding scores have no fixed scale, so
  calibrate them with `--scores` on your own jobs.
- `rank`, `rank_score`, `rank_reason` and `ranked_at` are saved in the db. The reason names the
  closest profile entries and the matched interest.

The poller ranks new jobs right after saving them. If ranking fails (for example Ollama is down),
the email still counts as handled and `python -m poller.ranker` picks the job up later.

## Training

### 1. Collect
Run the poller. Each model call made for an email is logged with its raw input.
Calls logged without a raw input are ignored. Resume generations are logged too
(see "Making resumes").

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
To add a field, add it to `COLUMNS` in `jobdb.py`; `init_db()` adds the column to an existing
database on the next run. To have the model fill it in, also add it to `TEXT_FIELDS` or
`LIST_FIELDS` in `extractor.py` (list fields also go in `LIST_FIELDS` in `jobdb.py`) and
describe it in `prompts/extractor.txt`.

Two groups of columns are not filled by the extractor:

| Columns | Filled by | Meaning |
|---|---|---|
| `job_rank`, `rank_score`, `rank_reason`, `ranked_at` | the ranker (planned) | 1-5 fit rank (5 is best), the raw score, a short reason, when it was ranked. `NULL` means not ranked yet |
| `resume_path`, `cover_letter_path`, `resume_generated_at` | `resumegenerator` | where the generated PDFs are, relative to the project root, and when |

Helpers in `jobdb.py`:

| Function | Effect |
|---|---|
| `add_job(job)` | insert a job; returns `True` if added, `False` if duplicate or invalid |
| `add_job_id(job)` | same, but returns the new job's id, or `None` |
| `list_jobs(order="new" or "rank")` | all jobs, newest first or best rank first (unranked last) |
| `unranked_jobs()` | jobs with no rank yet, oldest first |
| `set_rank(id, rank, score, reason)` | save a rank (clamped to 1-5) |
| `set_resume(id, resume_path, cover_letter_path)` | record where a job's resume files are |

```bash
python -m poller.jobdb list
python -m poller.jobdb list rank          # best rank first
python -m poller.jobdb unranked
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
| `resume_writer` | model, `min_chars` (400), `max_job_chars` (6000) |
| `ranker` | embedding model, `top_k`, `interest_weight`, `thresholds`, `fulltime_penalty` (optional section; all have defaults) |
| `training` | test set percentage, editor |
| `db` | journal mode, tracking parameters |

The three email roles start on `qwen2.5:7b-instruct`. `resume_writer` uses whatever model its
own section names.

## Privacy

Keep `data/` and `systemdata/` gitignored. The logs and `data/training/` contain email
text, and trained adapters can memorize it. Trained models are also copied into Ollama's
own model store. The browser profile contains your signed-in sessions. Export CSVs
into `data/`.

`systemdata/profile.json`, `data/resumes/` and `output_resume/` hold your personal details and
tailored resumes, so keep all three out of git as well.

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
- `resumegenerator` writing its paths into the db with `set_resume`
- Job scraper for internships and co-ops