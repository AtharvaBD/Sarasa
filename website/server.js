// Local website for sarasa. Reads jobs through the Python package so the rules live in one place.
const express = require("express");
const fs = require("fs");
const path = require("path");
const { spawn, execFile } = require("child_process");

const ROOT = path.resolve(__dirname, "..");
const DATA = path.join(ROOT, "data");
const RESUMES = path.join(DATA, "resumes");
const OUTPUT = path.join(ROOT, "output_resume");
const ADDLINK = path.join(__dirname, "addlink.py"); 
const PYTHON = process.env.PYTHON || "python";
const PORT = process.env.PORT || 3000;
const NEEDED = { email_classifier: 120, job_extractor: 100, link_resolver: 60, resume_writer: 30 }; // train + test minimums
const ALLOWED_ORIGINS = new Set([`http://localhost:${PORT}`, `http://127.0.0.1:${PORT}`]);
const safe = (id) => String(id).replace(/[^\w.-]/g, "_");
const running = new Map(); // job id (or "_all") -> { state, message }

const lines = (file) => { try { return fs.readFileSync(file, "utf8").split("\n").filter(Boolean); } catch { return []; } };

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

function launch(key, args) {
  running.set(key, { state: "running" });
  let err = "";
  const p = spawn(PYTHON, ["-m", "resumegenerator.generator", ...args], { cwd: ROOT });
  p.stderr.on("data", (d) => (err += d));
  p.on("error", (e) => running.set(key, { state: "error", message: e.message }));
  p.on("close", (code) =>
    code === 0 ? running.delete(key)
               : running.set(key, { state: "error", message: err.trim().split("\n").slice(-2).join(" ") || `exit code ${code}` }));
}

const app = express();

// Block cross-site POSTs: a page on another site must not be able to start resume runs.
app.use((req, res, next) => {
  if (req.method === "POST") {
    const origin = req.get("origin");
    if (!origin || !ALLOWED_ORIGINS.has(origin)) return res.status(403).json({ error: "Forbidden origin" });
  }
  next();
});

app.use(express.static(path.join(__dirname, "public")));

app.get("/api/jobs", async (req, res) => {
  try {
    const jobs = (await getJobs()).map((j) => {
      const r = running.get(safe(j.id));
      const done = fs.existsSync(path.join(RESUMES, safe(j.id) + ".json"));
      return { ...j, resume: r ? r.state : done ? "done" : "none", resume_error: r && r.message };
    });
    res.json({ jobs, batch: running.get("_all") || null });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.get("/api/status", async (req, res) => {
  try {
    const jobs = await getJobs();
    const eligible = jobs.filter((j) => j._eligible).length;
    const made = fs.existsSync(RESUMES) ? fs.readdirSync(RESUMES).filter((f) => f.endsWith(".json")).length : 0;
    const roles = Object.entries(NEEDED).map(([role, needed]) => {
      const dir = path.join(DATA, "training", role);
      return { role, needed, labels: lines(path.join(dir, "labels.jsonl")).length, runs: lines(path.join(dir, "runs.jsonl")).length };
    });
    const labelled = roles.filter((r) => r.labels >= r.needed).length;
    const trained = roles.filter((r) => r.runs > 0).length;
    const steps = [
      { title: "Collect", detail: `${jobs.length} jobs saved`, done: jobs.length > 0 },
      { title: "Label", detail: `${labelled} of ${roles.length} models have enough labels`, done: labelled === roles.length },
      { title: "Train", detail: `${trained} of ${roles.length} models trained`, done: trained === roles.length },
      { title: "Write resumes", detail: `${made} made, ${eligible} jobs ready`, done: eligible > 0 && made >= eligible },
    ];
    const first = steps.findIndex((s) => !s.done);
    res.json({ steps, current: first === -1 ? steps.length - 1 : first, roles });
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.get("/api/resume/:id", (req, res) => {
  const file = path.join(RESUMES, safe(req.params.id) + ".json");
  if (!fs.existsSync(file)) return res.status(404).json({ error: "No resume yet" });
  res.type("json").send(fs.readFileSync(file, "utf8"));
});

app.get("/api/pdf/:id", (req, res) => {          // ?cover=1 for the cover letter
  const prefix = safe(req.params.id) + "_";
  const isCover = (n) => n.endsWith("_cover_letter.pdf");
  const found = fs.existsSync(OUTPUT) && fs.readdirSync(OUTPUT).find((n) =>
    n.startsWith(prefix) && n.endsWith(".pdf") && isCover(n) === Boolean(req.query.cover));
  if (!found) return res.status(404).json({ error: "No PDF yet" });
  res.sendFile(path.join(OUTPUT, found));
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

// Add one job by link: the Python side fetches the page, asks the model if it is a job, and saves it.
app.post("/api/add-link", express.json(), async (req, res) => {
  const url = String((req.body || {}).url || "").trim();
  if (!/^https?:\/\/\S+$/i.test(url)) return res.status(400).json({ error: "Enter a full link starting with http:// or https://" });
  try {
    const out = await python([ADDLINK, url]);
    const last = out.trim().split("\n").filter(Boolean).pop() || "{}";
    cache.at = 0;                                  // so the new job shows up right away
    res.json(JSON.parse(last));
  } catch (e) { res.status(500).json({ error: e.message }); }
});

app.listen(PORT, "127.0.0.1", () => console.log(`sarasa website: http://localhost:${PORT}`));