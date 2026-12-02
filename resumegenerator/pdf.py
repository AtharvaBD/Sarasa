"""Draws resumes in the same layout as your own resume PDF: Arial, name and contact line at the top
left, section titles centered between two thin gray rules, hanging bullets, one page.
If the content is too long, the text is shrunk a little (down to 85%) to keep it on one page."""
import re
from pathlib import Path

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

W, H = 612, 792
LEFT, RIGHT = 43.2, 568.8
BULLET_X, TEXT_X = 61.2, 79.2
BOTTOM = H - 43.2
ASCENT = 0.905            # Arial: how far the top of a letter sits above the baseline, per point of size

_WIN, _MAC, _LIB = "/mnt/c/Windows/Fonts/", "/Library/Fonts/", "/usr/share/fonts/truetype/liberation/"
_ARIAL = [   # (regular, bold, italic); the first set found on this machine is used
    (_WIN + "arial.ttf", _WIN + "arialbd.ttf", _WIN + "ariali.ttf"),
    (_MAC + "Arial.ttf", _MAC + "Arial Bold.ttf", _MAC + "Arial Italic.ttf"),
    (_LIB + "LiberationSans-Regular.ttf", _LIB + "LiberationSans-Bold.ttf", _LIB + "LiberationSans-Italic.ttf"),
]
_fonts_cache = None


def _fonts():
    """(regular, bold, italic, has_bullet_glyph). Falls back to Helvetica, which has the same widths."""
    global _fonts_cache
    if _fonts_cache:
        return _fonts_cache
    for paths in _ARIAL:
        if all(Path(p).exists() for p in paths):
            for name, p in zip(("Resume", "Resume-Bold", "Resume-Italic"), paths):
                pdfmetrics.registerFont(TTFont(name, p))
            _fonts_cache = ("Resume", "Resume-Bold", "Resume-Italic", True)
            return _fonts_cache
    _fonts_cache = ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", False)
    return _fonts_cache


def _wrap(text, size, avail, base):
    """Split text into lines that fit `avail` points. **bold** segments are supported.
    base is 0 (regular), 1 (bold) or 2 (italic). Returns lines of (text, font name) pieces."""
    fonts = _fonts()
    lines, cur, used = [], [], 0.0
    for part in re.split(r"(\*\*.+?\*\*)", str(text)):
        if not part:
            continue
        bold = len(part) > 4 and part.startswith("**") and part.endswith("**")
        font = fonts[1] if (bold or base == 1) else fonts[base]
        for piece in re.findall(r"\S+\s*|\s+", part[2:-2] if bold else part):
            if not cur and not piece.strip():
                continue
            word = pdfmetrics.stringWidth(piece.rstrip(), font, size)
            if cur and used + word > avail + 0.01:
                lines.append(cur)
                cur, used = [], 0.0
            cur.append((piece, font))
            used += pdfmetrics.stringWidth(piece, font, size)
    if cur:
        lines.append(cur)
    return lines


class _Doc:
    """Lays out one resume. With c=None it only measures (used to find the size that fits)."""

    def __init__(self, c, scale):
        self.c, self.s = c, scale
        self.reg, self.bold, self.ital, self.glyph = _fonts()
        self.size, self.lh = 10 * scale, 13.2 * scale
        self.b, self.gap, self.pages, self.fresh = 0.0, 0.0, 1, False

    def _new_page(self):
        self.pages += 1
        if self.c:
            self.c.showPage()

    def _next(self, pitch):
        """Baseline (distance from the top of the page) for the next line."""
        if self.fresh:
            self.fresh = False
        else:
            self.b += pitch
        if self.b > BOTTOM:
            self._new_page()
            self.b = 43.2 + ASCENT * self.size
        return self.b

    def _draw(self, line, x, b, size):
        if not self.c:
            return
        for text, font in line:
            self.c.setFont(font, size)
            self.c.drawString(x, H - b, text)
            x += pdfmetrics.stringWidth(text, font, size)

    def _rule(self, y):
        if self.c:
            self.c.setStrokeColorRGB(.6, .6, .6)
            self.c.setLineWidth(0)
            self.c.line(LEFT, H - y, RIGHT, H - y)

    def header(self, name, contact):
        if self.c:
            self.c.setFont(self.bold, 16)
            self.c.drawString(LEFT, H - 58.2, name)
        b = 71.55
        for i, line in enumerate(_wrap(contact, 10, RIGHT - LEFT, 0)):
            b = 71.55 + 11.5 * i
            self._draw(line, LEFT, b, 10)
        self.b, self.gap = b, 1.95

    def section(self, title):
        a = self.b + self.gap
        if a + 26 + self.lh > BOTTOM:
            self._new_page()
            a = 43.2
        self._rule(a)
        if self.c:
            self.c.setFont(self.bold, 11 * self.s)
            self.c.drawCentredString(W / 2, H - (a + 12.0), title)
        self._rule(a + 15)
        self.b, self.fresh = a + 15 + 10.05, True

    def text(self, text, base=0, indent=LEFT, bullet=False, pitch=None):
        for i, line in enumerate(_wrap(text, self.size, RIGHT - indent, base)):
            b = self._next(pitch or self.lh)
            if bullet and i == 0:
                self._bullet(b)
            self._draw(line, indent, b, self.size)
        self.gap = 3.95 * self.s

    def _bullet(self, b):
        if not self.c:
            return
        if self.glyph:
            self.c.setFont(self.reg, self.size)
            self.c.drawString(BULLET_X, H - b, "\u25cf")
        else:
            self.c.circle(BULLET_X + 3, H - b + 0.34 * self.size, 2.3, stroke=0, fill=1)

    def bullet(self, text):
        self.text(text, indent=TEXT_X, bullet=True)

    def entry(self, heading, role, bullets):
        self.text(heading, base=1)
        if role:
            self.text(role, base=2)
        for b in bullets or []:
            self.bullet(b)

    def draw(self, r):
        self.header(r.get("name", ""), r.get("contact", ""))
        if r.get("summary"):
            self.section("Summary")
            self.text(r["summary"], pitch=11.5 * self.s)
            self.gap = 1.95
        if r.get("skills"):
            self.section("Skills")
            for sk in r["skills"]:
                self.bullet(f"**{sk['category']}:** " + ", ".join(sk["items"]))
        if r.get("education"):
            self.section("Education")
            for ed in r["education"]:
                self.text(ed.get("school", ""), base=1)
                for line in ed.get("lines", []):
                    self.text(line)
        if r.get("experience"):
            self.section("Experience")
            for e in r["experience"]:
                role = ", ".join(x for x in (e.get("title"), e.get("dates")) if x)
                self.entry(e.get("company", ""), role, e.get("bullets"))
        if r.get("projects"):
            self.section("Personal Projects")
            for p in r["projects"]:
                self.entry(p.get("name", ""), "", p.get("bullets"))
        for title, key in (("Certifications", "certifications"), ("Awards", "awards")):
            if r.get(key):
                self.section(title)
                for item in r[key]:
                    self.bullet(item)
        return self.pages

def fits(resume, min_scale=0.94):
    """True if the resume fits on one page with text no smaller than 94% of normal size."""
    return _Doc(None, min_scale).draw(resume) == 1

def build_resume_pdf(path, resume):
    """Write the resume PDF. `resume` is core.assemble()'s result. Returns the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    scale = 1.0
    for scale in (1.0, 0.97, 0.94, 0.91, 0.88, 0.85):
        if _Doc(None, scale).draw(resume) == 1:
            break
    c = canvas.Canvas(str(path), pagesize=(W, H))
    c.setTitle(f"{resume.get('name', '')} resume")
    c.setAuthor(resume.get("name", ""))
    _Doc(c, scale).draw(resume)
    c.save()
    return path


def build_cover_letter_pdf(path, name, contact, text):
    """A plain letter with the same name and contact header."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    reg, bold = _fonts()[:2]
    left, right, size, pitch = 72, W - 72, 10.5, 14.5
    c = canvas.Canvas(str(path), pagesize=(W, H))
    c.setTitle(f"{name} cover letter")
    c.setAuthor(name)
    c.setFont(bold, 16)
    c.drawString(left, H - 72, name)
    c.setFont(reg, 10)
    c.drawString(left, H - 85, contact)
    c.setStrokeColorRGB(.6, .6, .6)
    c.setLineWidth(0)
    c.line(left, H - 91, right, H - 91)
    b = 91 + 26
    for para in [p.strip() for p in str(text).split("\n") if p.strip()]:
        for line in _wrap(para, size, right - left, 0):
            if b > BOTTOM:
                c.showPage()
                b = 72
            x = left
            for piece, font in line:
                c.setFont(font, size)
                c.drawString(x, H - b, piece)
                x += pdfmetrics.stringWidth(piece, font, size)
            b += pitch
        b += 8
    c.save()
    return path