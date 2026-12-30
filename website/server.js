// Local website for sarasa. Reads jobs through the Python package so the rules live in one place.
const express = require("express");
const fs = require("fs");
const path = require("path");
const { spawn, execFile } = require("child_process");

const CLEARRESUME = path.join(__dirname, "clearresume.py");
const ROOT = path.resolve(__dirname, "..");
const DATA = path.join(ROOT, "data");
const RESUMES = path.join(DATA, "resumes");
const OUTPUT = path.join(ROOT, "output_resume");
const COVERS = path.join(DATA, "cover_letters");
const COVER_OUTPUT = path.join(ROOT, "output_cover_letter");
const PDF_FOLDERS = { resume_writer: "corrected_resume", cover_letter_writer: "corrected_cover_letter" };
const ADDLINK = path.join(__dirname, "addlink.py");
const PYTHON = process.env.PYTHON || "python";
const PORT = process.env.PORT || 3000;
const NEEDED = { email_classifier: 120, job_extractor: 100, link_resolver: 60, resume_writer: 40, cover_letter_writer: 40 }; // train + test minimums
const ALLOWED_ORIGINS = new Set([`http://localhost:${PORT}`, `http://127.0.0.1:${PORT}`]);
const safe = (id) => String(id).replace(/[^\w.-]/g, "_");
const running = new Map(); // job id, "_all", "cover:<id>" or "cover:_all" -> { state, message }

const lines = (file) => { try { return fs.readFileSync(file, "utf8").split("\n").filter(Boolean); } catch { return []; } };

// ---------- shared log (what the pages show) ----------
const LOG_MAX = 1000;
let logSeq = 0;
const logBuf = [];
function log(src, text) {
  text = String(text).replace(/\x1b\[[0-9;]*[A-Za-z]/g, "").trim();
  if (!text) return;
  logBuf.push({ id: ++logSeq, t: Date.now(), src, text: text.slice(0, 500) });
  if (logBuf.length > LOG_MAX) logBuf.shift();
}
// Split a stream into lines; progress bars that redraw with \r only keep their last state.
function pipeLines(src, stream) {
  let rest = "";
  const lastPart = (s) => s.split("\r").filter(Boolean).pop() || "";
  stream.on("data", (d) => {
    const parts = (rest + d).split("\n");
    rest = parts.pop().slice(-5000);
    parts.forEach((l) => log(src, lastPart(l)));
  });
  stream.on("end", () => log(src, lastPart(rest)));
}

function python(args) {
  return new Promise((resolve, reject) =>
    execFile(PYTHON, args, { cwd: ROOT, maxBuffer: 1 << 28 }, (err, out, errOut) =>
      err ? reject(new Error((errOut || err.message).trim().split("\n").slice(-3).join(" "))) : resolve(out)));
}

let cache = { at: 0, jobs: [] };
async function getJobs() {
  if (Date.now() - cache.at > 4000) {
    cache = { at: Date.now(), jobs: JSON.parse(await python(["-m", "resumegenerator.jobs"])) };
  }
  return cache.jobs;
}

// ---------- resume and cover letter generation ----------
function launch(key, args, src = "resume", module = "resumegenerator.generator") {
  running.set(key, { state: "running" });
  log(src, `started: ${args.join(" ")}`);
  let err = "";
  const p = spawn(PYTHON, ["-m", module, ...args], { cwd: ROOT, env: { ...process.env, PYTHONUNBUFFERED: "1" } });
  p.stderr.on("data", (d) => (err += d));
  pipeLines(src, p.stdout);
  pipeLines(src, p.stderr);
  p.on("error", (e) => { running.set(key, { state: "error", message: e.message }); log(src, `error: ${e.message}`); });
  p.on("close", (code) => {
    cache.at = 0;
    if (code === 0) { running.delete(key); log(src, "finished"); }
    else {
      running.set(key, { state: "error", message: err.trim().split("\n").slice(-2).join(" ") || `exit code ${code}` });
      log(src, `failed (exit ${code})`);
    }
  });
}
const launchCover = (key, args) => launch(key, args, "cover", "coverlettergenerator.generator");

// ---------- background tasks: poller, scraper, training ----------
const tasks = new Map(); // name -> { state, label, cmd, startedAt, endedAt, stopping, proc }
const isRunning = (name) => tasks.get(name)?.state === "running";
const info = (t) => t && { state: t.state, label: t.label, cmd: t.cmd, startedAt: t.startedAt, endedAt: t.endedAt, stopping: t.stopping };

function startTask(name, label, args) {
  const p = spawn(PYTHON, args, { cwd: ROOT, detached: true, env: { ...process.env, PYTHONUNBUFFERED: "1" } });
  const t = { state: "running", label, cmd: "python " + args.join(" "), startedAt: Date.now(), stopping: false, proc: p };
  tasks.set(name, t);
  log(name, `started: ${t.cmd}`);
  pipeLines(name, p.stdout);
  pipeLines(name, p.stderr);
  p.on("error", (e) => { t.state = "error"; t.endedAt = Date.now(); log(name, `could not start: ${e.message}`); });
  p.on("close", (code, sig) => {
    cache.at = 0;                                   // jobs may have changed (added, ranked, removed)
    if (t.state === "error") return;
    t.endedAt = Date.now();
    t.state = t.stopping ? "stopped" : code === 0 ? "finished" : "error";
    log(name, `${t.state} (${sig || "exit " + code})`);
  });
}

function killGroup(t, sig) { try { process.kill(-t.proc.pid, sig); } catch {} }

function stopTask(name) {
  const t = tasks.get(name);
  if (!t || t.state !== "running") return false;
  t.stopping = true;
  log(name, "stopping...");
  killGroup(t, "SIGTERM");
  setTimeout(() => { if (t.state === "running") killGroup(t, "SIGKILL"); }, 10000);
  return true;
}

for (const sig of ["SIGINT", "SIGTERM"]) {
  process.on(sig, () => { for (const t of tasks.values()) if (t.state === "running") killGroup(t, "SIGTERM"); process.exit(0); });
}

const posInt = (v, max = 1000) => { const n = Number(v); return Number.isInteger(n) && n > 0 && n <= max ? n : null; };

// ---------- app ----------
const app = express();

// Block cross-site POSTs: a page on another site must not be able to start runs.
app.use((req, res, next) => {
  if (req.method === "POST") {
    const origin = req.get("origin");
    if (!origin || !ALLOWED_ORIGINS.has(origin)) return res.status(403).json({ error: "Forbidden origin" });
  }
  next();
});
app.use(express.json());
app.use(express.static(path.join(__dirname, "public")));

app.get("/api/jobs", async (req, res) => {
  try {
    const jobs = (await getJobs()).map((j) => {
      const r = running.get(safe(j.id));
      const done = fs.existsSync(path.join(RESUMES, safe(j.id) + ".json"));
      const c = running.get("cover:" + safe(j.id));
      const made = fs.existsSync(path.join(COVERS, safe(j.id) + ".json"));
      return { ...j, resume: r ? r.state : done ? "done" : "none", resume_error: r && r.message,
               cover: c ? c.state : made ? "done" : "none", cover_error: c && c.message };
    });
    res.json({ jobs, batch: running.get("_all") || null, coverBatch: running.get("cover:_all") || null });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.get("/api/log", (req, res) => {
  const since = Number(req.query.since) || 0;
  const reset = since > logSeq; // server restarted
  res.json({ lines: reset ? logBuf : logBuf.filter((l) => l.id > since), last: logSeq, reset });
});

app.get("/api/tasks", (req, res) => {
  res.json({ poller: info(tasks.get("poller")), scraper: info(tasks.get("scraper")),
             train: info(tasks.get("train")), apply: info(tasks.get("apply")) });
});

app.post("/api/tasks/:name/start", (req, res) => {
  const name = req.params.name, b = req.body || {};
  if (!["poller", "scraper", "train", "apply"].includes(name)) return res.status(404).json({ error: "Unknown task" });
  if (isRunning(name)) return res.status(409).json({ error: "Already running" });

  let args, label;
  if (name === "poller") {
    if (isRunning("train")) return res.status(409).json({ error: "Training is running. Stop it before starting the poller." });
    args = ["-m", "poller.gmailpoller"];
    if (b.once) args.push("--once");
    if (b.dry) args.push("--dry-run");
    const n = posInt(b.limit); if (n) args.push("--limit", String(n));
    label = "Poller";
  } else if (name === "scraper") {
    args = ["-m", "scraper.run"];
    if (b.dry) args.push("--dry-run");
    const n = posInt(b.limit); if (n) args.push("--limit", String(n));
    if (b.company) {
      if (!/^[\w .&-]{1,60}$/.test(String(b.company))) return res.status(400).json({ error: "Bad company name" });
      args.push("--company", String(b.company));
    }
    label = "Scraper";
  } else if (name === "apply") {
    if (isRunning("train")) return res.status(409).json({ error: "Training is running. Stop it before applying." });
    const id = posInt(b.job_id, 1e9);
    if (!id) return res.status(400).json({ error: "Bad job id" });
    args = ["-m", "applier.run", "--job", String(id)];
    label = `Applying to job ${id}`;
  } else {
    if (!(b.role in NEEDED)) return res.status(400).json({ error: "Unknown model role" });
    if (isRunning("poller") || isRunning("apply")) return res.status(409).json({ error: "The poller or an application is running. Stop it before training." });
    args = ["-m", `llm.trainers.${b.role}.train`];
    if (b.force) args.push("--force");
    label = `Training ${b.role}`;
  }
  startTask(name, label, args);
  res.status(202).json({ started: name });
});

app.post("/api/tasks/:name/stop", (req, res) => {
  if (!stopTask(req.params.name)) return res.status(409).json({ error: "Not running" });
  res.json({ stopping: req.params.name });
});

app.get("/api/training", (req, res) => {
  const roles = Object.entries(NEEDED).map(([role, needed]) => {
    const dir = path.join(DATA, "training", role), folder = PDF_FOLDERS[role];
    const ids = new Set(lines(path.join(dir, "labels.jsonl")).map((l) => { try { return JSON.parse(l).id; } catch { return null; } }));
    ids.delete(null);                              // half-written lines
    let pdfs = 0;
    if (folder) try { pdfs = fs.readdirSync(path.join(ROOT, folder)).filter((n) => n.endsWith(".pdf")).length; } catch {}
    return {
      role, needed, folder, pdfs,
      labels: ids.size,
      runs: lines(path.join(dir, "runs.jsonl")).length,
      label_cmd: `python -m llm.trainers.${role}.${folder ? "pdf_labels" : "live"}`,
    };
  });
  res.json({ roles });
});

app.get("/api/resume/:id", (req, res) => {
  const file = path.join(RESUMES, safe(req.params.id) + ".json");
  if (!fs.existsSync(file)) return res.status(404).json({ error: "No resume yet" });
  res.type("json").send(fs.readFileSync(file, "utf8"));
});

app.get("/api/pdf/:id", (req, res) => {          // ?cover=1 for the cover letter
  const dir = req.query.cover ? COVER_OUTPUT : OUTPUT;
  const prefix = safe(req.params.id) + "_";
  const found = fs.existsSync(dir) && fs.readdirSync(dir).find((n) => n.startsWith(prefix) && n.endsWith(".pdf"));
  if (!found) return res.status(404).json({ error: "No PDF yet" });
  res.sendFile(path.join(dir, found));
});

app.post("/api/generate/:id", (req, res) => {
  const key = safe(req.params.id);
  const state = running.get(key);
  if (state && state.state === "running") return res.status(409).json({ error: "Already running" });
  launch(key, ["--job", String(req.params.id)]);
  res.status(202).json({ started: key });
});

app.post("/api/generate-all", (req, res) => {
  const state = running.get("_all");
  if (state && state.state === "running") return res.status(409).json({ error: "Already running" });
  launch("_all", ["--auto"]);
  res.status(202).json({ started: "all" });
});

// Delete a job's resume: clear the db fields, then remove the PDFs and saved data.
app.post("/api/resume/:id/delete", async (req, res) => {
  const id = req.params.id;
  if (!/^\d+$/.test(id)) return res.status(400).json({ error: "Bad job id" });
  if (running.get(id)?.state === "running" || running.get("_all")?.state === "running")
    return res.status(409).json({ error: "A resume is being written. Wait for it to finish." });
  try {
    await python([CLEARRESUME, id]);               // db first: if this fails, nothing is deleted
    const removed = [];
    const rm = (f) => { try { fs.unlinkSync(f); removed.push(path.basename(f)); } catch {} };
    rm(path.join(RESUMES, id + ".json"));
    rm(path.join(RESUMES, id + ".md"));
    if (fs.existsSync(OUTPUT))
      for (const n of fs.readdirSync(OUTPUT))
        if (n.startsWith(id + "_") && n.endsWith(".pdf")) rm(path.join(OUTPUT, n));   // resume only
    running.delete(id);                            // also clears an old "Failed" state
    cache.at = 0;
    log("resume", `deleted resume for job ${id} (${removed.length} file(s))`);
    res.json({ ok: true, removed });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

// ---------- cover letters ----------
app.get("/api/cover/:id", (req, res) => {
  const file = path.join(COVERS, safe(req.params.id) + ".json");
  if (!fs.existsSync(file)) return res.status(404).json({ error: "No cover letter yet" });
  res.type("json").send(fs.readFileSync(file, "utf8"));
});

app.post("/api/generate-cover/:id", (req, res) => {
  const key = "cover:" + safe(req.params.id);
  if (running.get(key)?.state === "running") return res.status(409).json({ error: "Already running" });
  launchCover(key, ["--job", String(req.params.id)]);
  res.status(202).json({ started: key });
});

app.post("/api/generate-cover-all", (req, res) => {
  if (running.get("cover:_all")?.state === "running") return res.status(409).json({ error: "Already running" });
  launchCover("cover:_all", ["--auto"]);
  res.status(202).json({ started: "all" });
});

app.post("/api/cover/:id/delete", async (req, res) => {
  const id = req.params.id;
  if (!/^\d+$/.test(id)) return res.status(400).json({ error: "Bad job id" });
  if (running.get("cover:" + id)?.state === "running" || running.get("cover:_all")?.state === "running")
    return res.status(409).json({ error: "A cover letter is being written. Wait for it to finish." });
  try {                                            // db first: if this fails, nothing is deleted
    await python(["-c", "import sys; from poller import jobdb; jobdb.clear_cover_letter(int(sys.argv[1]))", id]);
    const removed = [];
    const rm = (f) => { try { fs.unlinkSync(f); removed.push(path.basename(f)); } catch {} };
    rm(path.join(COVERS, id + ".json"));
    if (fs.existsSync(COVER_OUTPUT))
      for (const n of fs.readdirSync(COVER_OUTPUT))
        if (n.startsWith(id + "_") && n.endsWith(".pdf")) rm(path.join(COVER_OUTPUT, n));
    running.delete("cover:" + id);
    cache.at = 0;
    log("cover", `deleted cover letter for job ${id} (${removed.length} file(s))`);
    res.json({ ok: true, removed });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

// Add one job by link: the Python side fetches the page, asks the model if it is a job, and saves it.
app.post("/api/add-link", async (req, res) => {
  const url = String((req.body || {}).url || "").trim();
  if (!/^https?:\/\/\S+$/i.test(url)) return res.status(400).json({ error: "Enter a full link starting with http:// or https://" });
  log("add-link", `reading ${url}`);
  try {
    const out = await python([ADDLINK, url]);
    const last = out.trim().split("\n").filter(Boolean).pop() || "{}";
    const result = JSON.parse(last);
    cache.at = 0;                                  // so the new job shows up right away
    log("add-link", result.ok ? `added ${result.job.company} - ${result.job.title}` : `not added: ${result.reason}`);
    res.json(result);
  } catch (e) {
    log("add-link", `failed: ${e.message}`);
    res.status(500).json({ error: e.message });
  }
});

// ---------- applications (the browser fills forms; you review here) ----------
const APPS = path.join(DATA, "applications");
const FIELD_ID = /^f\d+_\d+$/;

app.get("/api/applications/:id", (req, res) => {
  if (!/^\d+$/.test(req.params.id)) return res.status(400).json({ error: "Bad job id" });
  try { res.type("json").send(fs.readFileSync(path.join(APPS, req.params.id, "session.json"), "utf8")); }
  catch { res.status(404).json({ error: "No application session yet" }); }
});

app.post("/api/applications/:id/inbox", (req, res) => {
  const id = req.params.id;
  if (!/^\d+$/.test(id)) return res.status(400).json({ error: "Bad job id" });
  const t = tasks.get("apply");
  if (!t || t.state !== "running" || !t.cmd.endsWith(" " + id))
    return res.status(409).json({ error: "The browser session for this job isn't running. Press Start." });
  const b = req.body || {}, answers = {};
  for (const [k, v] of Object.entries(b.answers || {})) {
    if (!FIELD_ID.test(k)) continue;
    if (typeof v === "string" || typeof v === "boolean" || (Array.isArray(v) && v.every((x) => typeof x === "string"))) answers[k] = v;
  }
  const remember = (Array.isArray(b.remember) ? b.remember : []).filter((k) => FIELD_ID.test(k));
  const dir = path.join(APPS, id), file = path.join(dir, "inbox.json");
  let old = {};
  try { old = JSON.parse(fs.readFileSync(file, "utf8")); } catch {}
  const msg = {
    answers: { ...(old.answers || {}), ...answers },
    remember: [...new Set([...(old.remember || []), ...remember])],
    rescan: Boolean(old.rescan || b.rescan),
  };
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(file + ".tmp", JSON.stringify(msg));
  fs.renameSync(file + ".tmp", file);              // atomic, so Python never reads half a file
  log("apply", b.rescan ? "rescan requested" : `sent ${Object.keys(answers).length} answer(s) to the browser`);
  res.status(202).json({ queued: true });
});

app.post("/api/applications/:id/submitted", async (req, res) => {
  if (!/^\d+$/.test(req.params.id)) return res.status(400).json({ error: "Bad job id" });
  try {
    await python(["-m", "poller.jobdb", "applied", req.params.id, "1"]);
    cache.at = 0;
    log("apply", `job ${req.params.id} marked as applied`);
    res.json({ ok: true });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.listen(PORT, "127.0.0.1", () => console.log(`sarasa website: http://localhost:${PORT}`));