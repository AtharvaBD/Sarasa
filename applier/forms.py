"""Find form fields on a page, fill them, and read them back. This module never clicks buttons."""
import re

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
        _loc(page, f["id"]).set_input_files(value)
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
    got = read(page, f)
    if f["type"] == "checkboxes":
        return sorted(got) == sorted(want), got
    if f["type"] == "checkbox":
        return bool(got) == bool(want), got
    if f["type"] == "file":
        return bool(got), got
    return _flat(got) == _flat(want), got