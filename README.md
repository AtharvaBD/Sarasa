# Sarasa

Reads your Gmail, finds job opportunities with local LLMs (Ollama), follows links to the
real job description, and saves each job to a SQLite database. A scraper also looks for
internships and co-ops at companies you choose, including ones with no public job API: a
browser agent navigates their sites like a person would. Each saved job gets a 1-5 fit rank
against your profile. You can label the models' guesses and fine-tune a separate model for
each job. Gmail access is read-only.

A second tool, `resumegenerator`, turns each saved job into a tailored one-page resume PDF
from your own master profile, and writes a cover letter when the posting asks for one. The
location of every generated resume is saved in the database.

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

Scraper:   companies.json -> list postings (Greenhouse / Lever / Ashby / Workday APIs,
           or the browser agent for any other site) -> title filter (intern, co-op)
           -> skip links already saved -> description -> extractor -> save -> ranker

           Browser agent: scan page -> classify (home / career page / listing / job /
           login / create account) -> rank links by embeddings -> click -> repeat;
           at a listing: search "intern" and "co-op", page through, collect job links

Training:  poller logs model calls -> live trainer (you label) -> LoRA training
           -> compare on test set -> switch only if the new model wins

Resumes:   jobs table -> validity check -> resume_writer model (JSON answer)
           -> guard (warnings) -> assemble (profile facts only) -> fill the page
           -> resume PDF (+ cover letter PDF) and .json / .md for the website
           -> paths saved in the jobs table
```

## Layout

```
setup/              environment setup (setup.sh) and PASS/FAIL checklist (check.py)
poller/
  config.json       all settings
  config.py         loads settings, resolves paths
  gmailpoller.py    entry point: Gmail auth, fetching, cursor
  pipeline.py       classify -> extract -> save -> rank
  classifier.py     email labels and verdict log
  extractor.py      job fields, link following
  linkresolver.py   Playwright browser, finds the posting page
  ranker.py         ranks each job 1-5 against your profile (embeddings, no text generated)
  llm_client.py     model calls and the call log
  jobdb.py          SQLite storage and small CLI
  progress.py       progress bar, stage timings, ETA
  prompts/          classifier.txt, extractor.txt, link_picker.txt
scraper/
  run.py            entry point: lists postings, skips known ones, saves the rest
  companies.json    the companies to watch and the title filter
  addcompany.py     adds companies by hand or imports them from a GitHub list
  settings.py       loads companies.json
  filters.py        keeps internship / co-op titles, drops excluded ones
  greenhouse.py     Greenhouse boards (public JSON API)
  lever.py          Lever boards (public JSON API)
  ashby.py          Ashby boards (public JSON API)
  workday.py        Workday career sites (public JSON endpoint)
  browser.py        browser agent for sites with no API: navigates, searches, logs in
  embed.py          text embeddings from Ollama, used to rank links and buttons
  vault.py          private storage in systemdata/: logins, sessions, remembered pages
  ingest.py         one posting -> extractor -> save
  text.py           HTML to plain text
llm/
  setup.py          starts Ollama and downloads the configured models
  models/<role>/    spec.json: base model and training settings
  trainers/common/  data, labeling loop, training, export, switching
  trainers/<role>/  live.py (labeling) and train.py (model input, scoring)
resumegenerator/
  generator.py      entry point: picks jobs, generates, prints progress
  core.py           model input, model call, checks, assembling, saving files and db paths
  jobs.py           reads jobs through poller.jobdb, decides which deserve a resume
  pdf.py            draws the one-page resume and the cover letter (reportlab)
  backfill.py       records the paths of resumes made before the db tracked them
  prompts/          resume_writer.txt
website/
  server.js         local web server: jobs API, start/stop tasks, shared log
  addlink.py        adds one job from a URL and ranks it
  package.json      express dependency (`npm start` runs `node --watch server.js`)
  sarasa.bat        Windows launcher: starts Ollama in WSL, then the server
  public/
    index.html      jobs page: run cards, activity log, sortable job table
    train.html      training page: label progress, label command, train/stop
    common.js       shared helpers (DOM, API calls, log polling)
    style.css       shared styles
```

The roles are `email_classifier`, `job_extractor`, `link_resolver` and `resume_writer`.
The first three work on emails. `resume_writer` works on jobs already in the database and has
its own entry point (see "Making resumes"). Its trainer files live in
`llm/trainers/resume_writer/` and build the model input with `core.messages`, so generating,
labeling and training all see the same prompt. The ranker is not a trained role: it uses a
small embedding model and has nothing to label or train (see "Ranking jobs"). The scraper
reuses the job extractor, and its browser agent reuses the ranker's embedding model
(`nomic-embed-text`) to pick links; it adds no new model.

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
ollama pull nomic-embed-text    # the ranker's and the scraper's embedding model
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
| `--dry-run` | saves no jobs, ranks, processed marks or cursor (still writes both model logs) |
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
- Ranks the saved job right away (see "Ranking jobs"). If ranking fails, the job is still saved and
  `python -m poller.ranker` catches up later.
- Returns a JSON result indicating whether the job was saved, whether it is ready for resume
  generation, and its `rank` (1-5, or `null` if ranking failed).

Manual URL submissions use the same configured classifier and extractor as Gmail submissions. They do not require separate models.

Example:

```bash
python website/addlink.py "https://apply.workable.com/company/j/JOB_ID"
```

The command prints one JSON line indicating success or failure.

## Scraping internships and co-ops

`scraper/` finds postings at the companies listed in `scraper/companies.json` and saves the ones
whose title says intern, internship or co-op. It never touches Gmail. It needs Ollama (the job
extractor, plus the embedding model for the browser agent) and, for the browser agent,
Playwright with Chromium.

```bash
python -m scraper.run --dry-run             # list what is new, save nothing (no extractor runs)
python -m scraper.run --limit 5             # save at most 5 new postings, then rank them
python -m scraper.run --company spacex      # one company; also runs it if it is disabled
python -m scraper.run --company boeing --show   # watch the browser window
```

| Flag | Effect |
|---|---|
| `--dry-run` | list the new postings and stop; saves and ranks nothing, runs no extractor |
| `--limit N` | save at most N new postings |
| `--company TEXT` | only companies whose name contains TEXT (runs disabled ones too) |
| `--show` | show the browser window instead of running it hidden (needed for Google sign-in) |

How it works:
1. Each company is read through its source type (below), and titles are checked against the
   `include` and `exclude` patterns in `companies.json`.
2. Postings whose link is already in the database are skipped before any model runs.
3. For each new posting the description is fetched, the job extractor pulls the fields, the
   company name from `companies.json` replaces the model's guess, and the job is saved with
   `source` set to `scraper:<source type>`.
4. New jobs are ranked at the end of the run.

Scraped postings skip the email classifier: they come from career sites, so they are already
known to be jobs. A job also saved earlier from an email under a different link can be saved
twice, because duplicates are matched on company, title and link.

### Source types

| `source` | Used for | Needs in `companies.json` |
|---|---|---|
| `greenhouse` | companies on Greenhouse (public JSON API) | `token`, the board name in `boards.greenhouse.io/<token>` |
| `lever` | companies on Lever (public JSON API) | `token`, the name in `jobs.lever.co/<token>` |
| `ashby` | companies on Ashby (public JSON API) | `token`, the name in `jobs.ashbyhq.com/<token>` |
| `workday` | companies on Workday (public JSON endpoint) | `host`, `tenant`, `site` (first path segment of any job link on that site); optional `searches` (default `intern`, `co-op`) |
| `browser` | any other site | `start`, any page of the company's site (the home page is fine) |

Use an API source whenever one exists: it is fast and exact. `browser` is the fallback.

### The browser agent

For a `browser` company you give only a start URL. `scraper/browser.py` then works the way a
person would:

1. **Look.** It reads the whole page (text, links, buttons, form fields) and decides what kind
   of page it is: home, career page, job listing, job description, login, create-account,
   application form, or a bot check.
2. **Choose.** On a home or career page it ranks every link and button against what it is
   looking for ("careers", then "internships") using text embeddings, plus keyword hints and a
   small bonus for navbar and footer links. It opens the best few, one at a time, and goes
   back if one leads nowhere.
3. **Repeat.** It looks at the new page and decides again.
4. **Collect.** At a listing it types "intern", then "co-op" into the site's search box, clicks
   "next" or "load more" (up to 8 pages), and keeps links that look like jobs. The title filter
   then keeps internships and co-ops. Each description is read in the same browser session, so
   pages behind a login still work.
5. **Remember.** The listing page it found is saved per company, so the next run goes straight
   there.

Header "Sign in" links are ignored until a first pass finds nothing. A login page that appears
on the way is handled as described below. Application forms are never filled in.

Limits per company: depth 4, 40 page looks, 4 candidate links tried per page. A page showing a
bot check ends that company's run with a message.

### Logins

When the agent reaches a login page it has no saved account for, it asks once in the terminal:

| Key | Effect |
|---|---|
| `l` | you already have an account: enter email and password |
| `c` | create one: it asks your email and name once, generates a password, fills the form |
| `g` | continue with Google: you click through in the browser window (needs `--show`) |
| `s` | skip this company for now |

It remembers the choice per site. After a successful create it marks the site as login-only,
so later runs log in instead of creating again. A failed login is flagged, and it asks again
on the next run.

Everything private is kept in `systemdata/` (override with `SCRAPER_SYSTEMDATA`):

| File | Holds |
|---|---|
| `scraper_vault.json` | per-site email, password and mode (login, create, google), plus your profile for new accounts. Plain text, owner-only permissions |
| `scraper_sessions/<company>.json` | browser cookies, so a login lasts across runs |
| `scraper_memory.json` | the listing page found for each company |

To forget a site, delete its entry in `scraper_vault.json`. If a login needs a prompt and
there is no terminal (the website, a scheduled run), that company is skipped with a message
telling you the command to run once in a terminal. A site that emails a verification link or
code needs you to confirm it, then rerun.

### Adding companies

`scraper/addcompany.py` edits `companies.json` for you.

```bash
# one company by hand
python -m scraper.addcompany https://boards.greenhouse.io/stripe
python -m scraper.addcompany "Stripe" https://stripe.com/jobs

# import from an online list (preview first)
python -m scraper.addcompany --github OWNER/REPO --dry-run
python -m scraper.addcompany --github OWNER/REPO
python -m scraper.addcompany --github https://raw.githubusercontent.com/.../README.md
python -m scraper.addcompany --github OWNER/REPO --include-browser --max 20

# housekeeping
python -m scraper.addcompany --list
python -m scraper.addcompany --remove "Stripe"
```

- A Greenhouse, Lever, Ashby or Workday URL picks the right source, and the board's API is
  checked before the company is added. If it does not answer, the company is added as a
  `browser` company instead. Any other URL becomes a `browser` company starting there.
- `--github` takes `OWNER/REPO` (it tries `.github/scripts/listings.json`, then `README.md`,
  on the dev, main and master branches) or any raw README or JSON URL. It reads HTML and
  markdown tables, recognises the job boards above from each row's links, and adds the new
  ones whose API answers. Rows on other sites are added only with `--include-browser`, because
  each one means a slow browser run.
- Companies already in `companies.json` (same name or same job board) are skipped.
- `--max N` limits an import and `--dry-run` shows what would be added without changing the file.
- The file is rewritten as indented JSON on each change.

### Companies

SpaceX and Neuralink use Greenhouse. Eli Lilly, Boeing, John Deere, Abbott, Siemens, Siemens
Healthineers, IBM, AbbVie and Asahi Kasei are `browser` companies that start at their site's
home page. Set `"enabled": false` (and an optional `note`) on any entry to pause it; a paused
company is skipped, and `--company` still runs it.

The title filter is in the same file: `include` and `exclude` are regular expressions matched
against the posting title, case-insensitive.

### Known limits
- A big catalog with no search box is read only for its first few pages, so interns can be missed.
- Bot checks and CAPTCHAs stop a company's run; the agent does not try to get past them.
- It does not read your inbox, so email verification needs you.
- Sites that rely on hover-only menus are reached through the footer links instead.

## Ranking jobs

`poller/ranker.py` gives every saved job a 1-5 fit rank (5 is best). It uses embeddings: a
small local model turns text into numbers that capture meaning, and closeness between two
texts is the score. It generates no text and needs no GPU.

Setup: `ollama pull nomic-embed-text`. Ranking needs `systemdata/profile.json`.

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
- Each interest in the profile is embedded separately. The job gets the score of its
  best-matching interest, and the final score is
  `(1 - interest_weight) * fit + interest_weight * interest` (default weight 0.25). With no
  interests listed, only fit is used. Short, specific phrases work best ("robotics",
  "brain-computer interfaces").
- Postings that are not internships or co-ops lose `fulltime_penalty` (default 0.08).
- Four `thresholds` turn the score into ranks 1-5. Embedding scores have no fixed scale, so
  calibrate them with `--scores` on your own jobs.
- `job_rank`, `rank_score`, `rank_reason` and `ranked_at` are saved in the db. The reason names
  the closest profile entries and the matched interest.

The poller, `addlink.py` and the scraper rank new jobs right after saving them. If ranking
fails (for example Ollama is down), the job is still saved and `python -m poller.ranker` picks
it up later.

## Making resumes

`resumegenerator` reads the jobs the poller saved and writes one resume per job. It never
talks to Gmail, so it can run any time Ollama is up.

## Website

A local site for running the tools and browsing jobs. It listens on `127.0.0.1:3000` only and
reads jobs through `resumegenerator.jobs`, so the rules stay in Python.

```bash
cd ~/sarasa/website && npm install                  # first time only
PYTHON=/home/abd/miniconda3/envs/sarasa/bin/python npm start
```

Or double-click `website/sarasa.bat` on Windows. It frees port 3000, starts Ollama if needed,
and runs the server with the `sarasa` env's Python. `PYTHON` must be the env's Python, or the
poller fails with `No module named 'bs4'`.

**Jobs page (`/`)**
- Run cards start and stop the poller and the scraper, with their main flags
  (`--once`, `--dry-run`, `--limit`, `--company`).
- The scraper started from the site has no terminal, so a company that needs a login prompt is
  skipped with a message. Run it once from a terminal (`python -m scraper.run --company <name>
  --show`) to save the login; after that the site can run it.
- The Activity box shows the output of everything the site started: poller, scraper,
  training, resume runs and add-link. It lives in server memory (last 1000 lines) and resets
  when the server restarts.
- The job table sorts on every column (click a header again to reverse). Empty values
  always sort last. There is also a search box, a minimum-rank filter and a "ready for a
  resume" filter.
- Click a row for the details panel: resume preview, PDF buttons, cover letter.

**Training page (`/train.html`)**
- Shows label progress per role against the minimum, how many times it was trained, and the
  label command to copy. Labeling is interactive, so it stays in a terminal.
- Train starts `llm.trainers.<role>.train`; Stop ends it. "Ignore minimum counts" is `--force`.
- Training will not start while the poller runs, and the poller will not start while training runs.

**Stopping.** Each task runs in its own process group. Stop sends SIGTERM to the group
(so Playwright and other child processes end too), and SIGKILL after 10 seconds.

**API (all POSTs must come from `localhost:3000`)**

| Route | Effect |
|---|---|
| `GET /api/jobs` | jobs plus resume state |
| `GET /api/log?since=N` | new log lines |
| `GET /api/tasks` | state of poller, scraper, training |
| `POST /api/tasks/<poller\|scraper\|train>/start` | start with options in the JSON body |
| `POST /api/tasks/<name>/stop` | stop |
| `GET /api/training` | label and run counts per role |
| `POST /api/generate/<id>`, `/api/generate-all` | make resumes |
| `POST /api/add-link` | add a job from a URL |

If a button gives "Not Found", an old server is still running: `pkill -f "node.*server.js"`
and restart.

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
   `interests` is used by the resume writer for the summary and by the ranker to score jobs.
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
python -m resumegenerator.backfill                     # record paths of resumes made earlier
```

Use exactly one of `--auto` or `--job`.

If you already have resumes from before the db tracked them, run `backfill` once before the
first `--auto`; otherwise `--auto` regenerates them.

| Flag | Effect |
|---|---|
| `--auto` | go through all jobs that pass the validity check and have no resume yet (no `resume_path` in the db, or the PDF is missing) |
| `--job ID` | generate for this job id, even if it would fail the check |
| `--limit N` | with `--auto`: at most N jobs |
| `--force` | with `--auto`: redo jobs that already have a resume |
| `--dry-run` | print the resume as markdown; saves no files, writes nothing to the db and logs no model call |

A job passes the validity check when it has a real company (not Handshake, LinkedIn, Indeed,
Glassdoor or ZipRecruiter) and a title, at least two of description / responsibilities /
requirements-or-skills, and at least `min_chars` characters of text between them.
`python -m resumegenerator.jobs` prints every job as JSON with `_eligible` and `_reason`
fields, plus `rank` and `resume_path` (the website uses this).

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
- The jobs table records `resume_path`, `cover_letter_path` and `resume_generated_at` once the
  files are written. Paths are relative to the project root. A rerun without a cover letter
  clears the old cover letter path. `python -m resumegenerator.backfill` fills these in for
  resumes generated before the db tracked them.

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

## Training

### 1. Collect
Run the poller. Each model call made for an email is logged with its raw input.
Calls logged without a raw input are ignored. Resume generations are logged too
(see "Making resumes"). Ranker calls are not logged.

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
- After jobs are saved, every job that has no rank yet is ranked. A ranking failure never
  fails the email.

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

Some columns are not filled by the extractor:

| Columns | Filled by | Meaning |
|---|---|---|
| `job_rank`, `rank_score`, `rank_reason`, `ranked_at` | `poller/ranker.py` | 1-5 fit rank (5 is best), the raw score, a short reason, when it was ranked. `NULL` means not ranked yet |
| `resume_path`, `cover_letter_path`, `resume_generated_at` | `resumegenerator` | where the generated PDFs are, relative to the project root, and when |
| `source` | the scraper | `scraper:<source type>` (`greenhouse`, `lever`, `ashby`, `workday` or `browser`) for scraped jobs. Jobs from email and `addlink.py` leave it empty |

Helpers in `jobdb.py`:

| Function | Effect |
|---|---|
| `add_job(job)` | insert a job; returns `True` if added, `False` if duplicate or invalid |
| `add_job_id(job)` | same, but returns the new job's id, or `None` |
| `list_jobs(order="new" or "rank")` | all jobs, newest first or best rank first (unranked last) |
| `unranked_jobs()` | jobs with no rank yet, oldest first |
| `set_rank(id, rank, score, reason)` | save a rank (clamped to 1-5) |
| `set_resume(id, resume_path, cover_letter_path, generated_at)` | record where a job's resume files are |

```bash
python -m poller.jobdb list
python -m poller.jobdb list rank          # best rank first
python -m poller.jobdb unranked
python -m poller.jobdb count
python -m poller.jobdb export data/jobs.csv
python -m poller.jobdb applied <id> 1     # 0 to undo
```

In `list`, each job shows its rank (`4/5`, or `-` if unranked) and `[resume]` when a resume
has been generated.

## Configuration

Settings live in `poller/config.json`; training settings per role are in its `spec.json`.
The scraper's companies and title filter are in `scraper/companies.json`.

| Section | Controls |
|---|---|
| `paths` | where private files go |
| `gmail`, `poller` | query, skipped labels, pacing, retries, interval, backfill |
| `model` | Ollama address, timeouts, temperature, `num_ctx` (12288), `log_calls` |
| `classifier` | model, confidence threshold, input size |
| `extractor` | model, size limits, hop limit |
| `resolver` | model, browser timeouts, link filters |
| `resume_writer` | model, `min_chars` (400), `max_job_chars` (6000) |
| `ranker` | optional; `embed_model` (nomic-embed-text), `top_k` (3), `interest_weight` (0.25), `thresholds` (four cutoffs for ranks 2-5), `fulltime_penalty` (0.08), `max_job_chars` (2000) |
| `training` | test set percentage, editor |
| `db` | journal mode, tracking parameters |

The scraper's browser agent reads three optional environment variables instead of
`config.json`:

| Variable | Default | Controls |
|---|---|---|
| `SCRAPER_EMBED_MODEL` | `nomic-embed-text` | the embedding model used to rank links |
| `SCRAPER_SYSTEMDATA` | `systemdata/` | where logins, sessions and remembered pages are kept |
| `OLLAMA_HOST` | `http://localhost:11434` | the Ollama address for embeddings |

If the embedding model is missing, the agent prints a hint and falls back to keyword ranking.

The three email roles start on `qwen2.5:7b-instruct`. `resume_writer` uses whatever model its
own section names.

## Resetting

`python reset.py` deletes chosen data after asking: jobs database, resumes, logs, training
labels, trained `sarasa-*` Ollama models, Google token and credentials, browser profile, and
`profile.json`. Important items need you to type their name, an optional backup zip goes to
your home folder, and a final `RESET` is required. It refuses to run while the poller, scraper,
training or resume runs are active. `--dry-run` lists without deleting.

## Privacy

Keep `data/` and `systemdata/` gitignored. The logs and `data/training/` contain email
text, and trained adapters can memorize it. Trained models are also copied into Ollama's
own model store. The browser profile contains your signed-in sessions. Export CSVs
into `data/`.

`systemdata/profile.json`, `data/resumes/` and `output_resume/` hold your personal details and
tailored resumes, so keep all three out of git as well.

The scraper's `systemdata/scraper_vault.json` holds career-site passwords in plain text (the
file is owner-only), and `systemdata/scraper_sessions/` holds signed-in browser cookies. Treat
both like the Google token: never commit them, and keep them out of backups you share.

## Testing

```bash
python debug/run.py                           # offline, no Gmail, Ollama or GPU needed
python -m poller.classifier --selftest        # needs Ollama
python -m poller.extractor --selftest         # needs Ollama
python -m poller.ranker --scores              # needs Ollama; prints scores, saves nothing
python -m scraper.run --company spacex --dry-run   # needs internet only; saves nothing
python -m scraper.run --company boeing --dry-run --show   # browser agent; needs Ollama embeddings
python -m scraper.addcompany --list           # offline; shows the configured companies
python setup/check.py                         # full PASS/FAIL checklist
python debug/check_llm.py                     # trainer checks (offline)
curl -s localhost:3000/api/tasks              # website is up and has the new routes
```

## Not done yet
- First GPU training and export run
- Ranker threshold calibration on real jobs
- Scraper: only the Greenhouse companies (SpaceX, Neuralink) have been run against live sites.
  The browser agent, the Lever and Ashby sources, the Workday source and `addcompany` are
  written but untested, and the browser agent will likely need selector fixes on specific
  company sites. "Precision Agriculture" still needs a specific company
- Delete `scraper/pagelinks.py`; the browser agent replaces it and nothing imports it
- Check that `reset.py` covers the scraper's private files in `systemdata/`
  (`scraper_vault.json`, `scraper_sessions/`, `scraper_memory.json`)
- Scraper: no way to answer a login prompt from the website; logins must be saved from a terminal
- `addlink.py` and the poller do not fill the `source` column yet
- Storing the full/partial flag, and a command to re-extract partial jobs
- Website: stop button for resume runs, one lock for all GPU users (scraper, resumes,
  training), persistent log, using db `resume_path` instead of file checks
- `check_llm.py` extractor test fails with `KeyError: 'links'` until `live.py` and `train.py`
  use `inp.get("links") or []`
- Optional: a small encoder for the classifier