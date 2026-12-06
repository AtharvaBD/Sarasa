"""Find form fields on a page, fill them, and read them back. This module never clicks buttons."""
import base64
import mimetypes
import re
from pathlib import Path

JS = r"""(prefix) => {
  const txt = (n) => ((n && n.textContent) || '').replace(/\s+/g, ' ').trim();
  const byIds = (s) => (s || '').split(/\s+/).filter(Boolean).map((i) => txt(document.getElementById(i))).join(' ').trim();
  const shown = (e) => { const s = getComputedStyle(e), r = e.getBoundingClientRect();
    return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0; };
  const labelOf = (e) => {
    let t = byIds(e.getAttribute('aria-labelledby'));
    if (!t && e.id) t = txt(document.querySelector('label[for="' + CSS.escape(e.id) + '"]'));
    if (!t) t = txt(e.closest('label'));
    if (!t) t = (e.getAttribute('aria-label') || '').trim();
    return t;
  };
  const groupLabel = (e) => {
    const fs = e.closest('fieldset'), lg = fs && fs.querySelector('legend');
    if (lg) return txt(lg);
    const g = e.closest('[role=radiogroup],[role=group]');
    return g ? (byIds(g.getAttribute('aria-labelledby')) || g.getAttribute('aria-label') || '') : '';
  };
  let n = 0; const groups = new Map(); const out = [];
  for (const e of document.querySelectorAll('input, textarea, select')) {
    const type = (e.tagName === 'INPUT' ? e.type : e.tagName).toLowerCase();
    if (['hidden','submit','button','image','reset','password','search'].includes(type) || e.disabled) continue;
    const box = type === 'radio' || type === 'checkbox';
    const lab = e.closest('label');
    if (type !== 'file' && !(shown(e) || (box && lab && shown(lab)))) continue;
    const id = prefix + (n++);
    e.setAttribute('data-sarasa-id', id);
    const required = e.required || e.getAttribute('aria-required') === 'true';
    if (box) {
      const key = type + ':' + (e.name || id);
      if (!groups.has(key)) {
        const g = {id, type, label: groupLabel(e), required, options: [], opt_ids: [], current: type === 'radio' ? '' : []};
        groups.set(key, g); out.push(g);
      }
      const g = groups.get(key), name = labelOf(e) || e.value;
      g.options.push(name); g.opt_ids.push(id); g.required = g.required || required;
      if (e.checked) { if (type === 'radio') g.current = name; else g.current.push(name); }
      continue;
    }
    const f = {id, type, label: labelOf(e) || e.placeholder || '', required, options: [], current: e.value || ''};
    if (type === 'select') {
      f.options = [...e.options].filter((o) => o.value !== '').map((o) => txt(o));
      f.current = e.value !== '' && e.selectedOptions[0] ? txt(e.selectedOptions[0]) : '';
    }
    if (type === 'file') f.current = e.files && e.files.length ? e.files[0].name : '';
    out.push(f);
  }
  for (const g of out) if (g.type === 'checkbox' && g.options.length === 1) {
    g.label = g.label ? g.label + ' ' + g.options[0] : g.options[0];
    g.current = g.current.length > 0; g.options = []; g.opt_ids = [];
  }
  return out;
}"""

SELECTED = r"e => e.value === '' || !e.selectedOptions[0] ? '' : e.selectedOptions[0].textContent.replace(/\s+/g, ' ').trim()"
FILENAME = "e => e.files && e.files.length ? e.files[0].name : ''"

CLOSED = re.compile(
    r"no longer (open|available|accepting)"
    r"|(position|job|role|posting|opening|requisition) (has been |is |was )?(closed|filled|removed|cancell?ed)"
    r"|(job|position|role|posting|opening) (is )?(no longer|not) (available|active|open|accepting)"
    r"|not accepting (any )?applications|applications? (for this \w+ )?(is|are|have been) closed"
    r"|posting has (closed|expired)|(job|page) (you.re|you are) looking for (can.t|cannot|could not|doesn.t|does not)"
    r"|(this )?job (has )?expired|we couldn.t find (that|this) (job|page)", re.I)

# The only buttons that may be clicked to reach a form. Anything that could submit is excluded.
OPEN = re.compile(r"^(apply( now| here| today| online| externally| manually| for this (job|position|role|internship))?"
                  r"|apply to this (job|position|role)|start( your| an)? application|begin application|i.?m interested)\W*$", re.I)
NOT_OPEN = re.compile(r"submit|send|next|continue|save|review|quick|easy|one.?click|1.?click|already|linkedin|indeed"
                      r"|autofill|sign|log ?in|google|resume|cv", re.I)

_SHOWN = ("const shown = (e) => { const s = getComputedStyle(e), r = e.getBoundingClientRect();"
          " return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0; };")

STATE_JS = "() => {" + _SHOWN + r""" return {
  text: (document.body ? document.body.innerText : '').slice(0, 6000),
  password: [...document.querySelectorAll('input[type=password]')].filter(shown).length}; }"""

OPEN_JS = "(rx) => {" + _SHOWN + r"""
  const re = new RegExp(rx[0], 'i'), no = new RegExp(rx[1], 'i');
  for (const e of document.querySelectorAll('a, button, [role=button], input[type=button]')) {
    const t = (e.innerText || e.value || e.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 40 || !re.test(t) || no.test(t) || e.disabled || !shown(e)) continue;
    e.setAttribute('data-sarasa-id', 'open0');
    return t;
  }
  return null; }"""

DROP_JS = "(prefix) => {" + _SHOWN + r"""
  const re = /(attach|upload|browse|drop|drag|select|choose|add).{0,40}(resume|cv|file|document)/i;
  let best = null, size = 1e9;
  for (const e of document.querySelectorAll('button, a, label, [role=button], div, span')) {
    if (!shown(e)) continue;
    const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length <= 90 && re.test(t) && t.length < size) { best = e; size = t.length; }
  }
  if (!best) return null;
  best.setAttribute('data-sarasa-id', prefix + '9999');
  return (best.innerText || '').replace(/\s+/g, ' ').trim(); }"""

DROP_EVENT = r"""(el, a) => {
  const bin = atob(a.b64), u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  const dt = new DataTransfer();
  dt.items.add(new File([u8], a.name, {type: a.type}));
  for (const t of ['dragenter', 'dragover', 'drop'])
    el.dispatchEvent(new DragEvent(t, {bubbles: true, cancelable: true, dataTransfer: dt})); }"""

LOGIN_JS = "(rx) => {" + _SHOWN + r"""
  const re = new RegExp(rx, 'i');
  const pws = [...document.querySelectorAll('input[type=password]')].filter(shown);
  if (pws.length !== 1) return {passwords: pws.length};
  const pw = pws[0]; pw.setAttribute('data-sarasa-id', 'login_pw');
  const scope = pw.closest('form') || document;
  let user = null;
  for (const i of scope.querySelectorAll('input'))
    if (shown(i) && !i.disabled && ['text', 'email', 'tel'].includes(i.type) && (i.compareDocumentPosition(pw) & 4)) user = i;
  if (user) user.setAttribute('data-sarasa-id', 'login_user');
  let go = null;
  for (const b of scope.querySelectorAll('button, input[type=submit], input[type=button], [role=button]')) {
    const t = (b.innerText || b.value || '').replace(/\s+/g, ' ').trim();
    if (shown(b) && re.test(t)) { b.setAttribute('data-sarasa-id', 'login_go'); go = t; break; }
  }
  return {passwords: 1, user: Boolean(user), go}; }"""


def look(page):
    """Visible text of the page and how many password fields it shows."""
    try:
        return page.evaluate(STATE_JS)
    except Exception:
        return {"text": "", "password": 0}


def open_button(page):
    """Tag the button that opens the application form and return its text, or None."""
    try:
        return page.evaluate(OPEN_JS, [OPEN.pattern, NOT_OPEN.pattern])
    except Exception:
        return None


def login_form(page, pattern):
    try:
        return page.evaluate(LOGIN_JS, pattern)
    except Exception:
        return {"passwords": 0}


def find_dropzone(page):
    """For pages with no file input at all: find an 'upload / drop your resume' area."""
    for i, frame in enumerate(page.frames):
        try:
            label = frame.evaluate(DROP_JS, f"f{i}_")
        except Exception:
            continue
        if label:
            return {"id": f"f{i}_9999", "type": "file", "label": label[:80], "required": True,
                    "options": [], "current": "", "dropzone": True}
    return None


def upload(page, f, path):
    """Real file input first. For an upload area: click and take the browse dialog, then simulate a drop."""
    loc = _loc(page, f["id"])
    if not f.get("dropzone"):
        loc.set_input_files(path)
        return
    try:
        with page.expect_file_chooser(timeout=4000) as chooser:
            loc.click(timeout=3000)
        chooser.value.set_files(path)
        return
    except Exception:
        pass
    data = Path(path).read_bytes()
    loc.evaluate(DROP_EVENT, {"name": Path(path).name, "b64": base64.b64encode(data).decode(),
                              "type": mimetypes.guess_type(path)[0] or "application/octet-stream"})


def uploaded(page, path):
    """Is the file's name visible anywhere on the page? (Upload areas have no input to read back.)"""
    name = Path(path).name
    for probe in (name, Path(name).stem[:14]):
        for frame in page.frames:
            try:
                if frame.get_by_text(probe).count():
                    return name
            except Exception:
                pass
    return ""

def scan(page):
    fields = []
    for i, frame in enumerate(page.frames):
        try:
            fields += frame.evaluate(JS, f"f{i}_")
        except Exception:
            pass
    return fields


def _loc(page, fid):
    frame = int(fid[1:].split("_")[0])
    return page.frames[frame].locator(f'[data-sarasa-id="{fid}"]')


def _check(loc):
    try:
        loc.check(timeout=3000)
    except Exception:
        loc.check(force=True, timeout=3000)


def fill(page, f, value):
    t = f["type"]
    if t == "radio":
        _check(_loc(page, f["opt_ids"][f["options"].index(value)]))
    elif t == "checkboxes":
        for label, oid in zip(f["options"], f["opt_ids"]):
            loc = _loc(page, oid)
            if label in value:
                _check(loc)
            else:
                loc.uncheck(force=True, timeout=3000)
    elif t == "checkbox":
        loc = _loc(page, f["id"])
        _check(loc) if value else loc.uncheck(force=True, timeout=3000)
    elif t == "select":
        loc = _loc(page, f["id"])
        try:
            loc.select_option(label=value, timeout=3000)
        except Exception:
            loc.select_option(value=value, timeout=3000)
    elif t == "file":
        upload(page, f, value)
        if f.get("dropzone"):
            page.wait_for_timeout(1800)
    else:
        _loc(page, f["id"]).fill(str(value), timeout=3000)


def read(page, f):
    t = f["type"]
    if t == "radio":
        return next((lab for lab, oid in zip(f["options"], f["opt_ids"]) if _loc(page, oid).is_checked()), "")
    if t == "checkboxes":
        return [lab for lab, oid in zip(f["options"], f["opt_ids"]) if _loc(page, oid).is_checked()]
    if t == "checkbox":
        return _loc(page, f["id"]).is_checked()
    if t == "select":
        return _loc(page, f["id"]).evaluate(SELECTED)
    if t == "file":
        return _loc(page, f["id"]).evaluate(FILENAME)
    return _loc(page, f["id"]).input_value()


def _flat(x):
    return re.sub(r"\W+", "", str(x)).lower()


def check(page, f, want):
    """Read the value back from the page. Returns (matches, what_the_page_shows)."""
    if f["type"] == "file":
        got = uploaded(page, want) if f.get("dropzone") else read(page, f)
        return bool(got), got
    got = read(page, f)
    if f["type"] == "checkboxes":
        return sorted(got) == sorted(want), got
    if f["type"] == "checkbox":
        return bool(got) == bool(want), got
    return _flat(got) == _flat(want), got