// Shared helpers for both pages.
const $ = (s) => document.querySelector(s);

// Everything from emails/logs is inserted as text, never as HTML.
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...kids.flat().filter((x) => x != null && x !== false));
  return n;
};

const api = async (url, opt) => {
  const r = await fetch(url, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};
const post = (url, body) =>
  api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });

// Log box: call pollLog(box) on a timer; it appends only new lines.
let lastLogId = 0;
async function pollLog(box) {
  const r = await api(`/api/log?since=${lastLogId}`);
  if (r.reset) box.replaceChildren();
  const stick = box.scrollTop + box.clientHeight >= box.scrollHeight - 30;
  for (const l of r.lines)
    box.append(el("div", { class: "ln" }, el("time", {}, new Date(l.t).toLocaleTimeString()), el("b", {}, l.src), l.text));
  while (box.childElementCount > 500) box.firstChild.remove();
  lastLogId = r.last;
  if (stick) box.scrollTop = box.scrollHeight;
}

const stateTag = { running: ["Running", "run"], stopped: ["Stopped", "idle"], finished: ["Finished", "ok"], error: ["Failed", "bad"], none: ["Idle", "idle"] };
function setTag(node, state) {
  const [text, cls] = stateTag[state] || stateTag.none;
  node.textContent = text;
  node.className = "tag " + cls;
}