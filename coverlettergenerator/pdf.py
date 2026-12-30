"""Draws a one-page cover letter in the same fonts and margins as the resume."""
from pathlib import Path

from reportlab.pdfgen import canvas

from resumegenerator.pdf import H, LEFT, RIGHT, W, _fonts, _wrap


def _draw(c, full, scale):
    """Lays out the letter and returns how far down it reaches. With c=None it only measures."""
    regular, bold = _fonts()[:2]
    size, pitch, gap = 11 * scale, 14.5 * scale, 9 * scale
    y = 58.2
    if c:
        c.setFont(bold, 16)
        c.drawString(LEFT, H - y, full["name"])

    def block(text, size, pitch):
        nonlocal y
        for line in _wrap(text, size, RIGHT - LEFT, 0):
            y += pitch
            if c:
                c.setFont(regular, size)
                c.drawString(LEFT, H - y, "".join(piece for piece, _ in line))

    block(full["contact"], 10, 13)
    y += 16
    for text in [full["date"], full["greeting"], *full["paragraphs"], "Sincerely,"]:
        y += gap
        block(text, size, pitch)
    y += gap
    block(full["name"], size, pitch)
    return y


def build_letter_pdf(path, full):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for scale in (1.0, 0.96, 0.92, 0.88, 0.85):
        if _draw(None, full, scale) <= H - 43.2:
            break
    else:
        raise ValueError("the letter does not fit on one page")
    c = canvas.Canvas(str(path), pagesize=(W, H))
    c.setTitle(f"{full['name']} cover letter")
    c.setAuthor(full["name"])
    _draw(c, full, scale)
    c.save()
    return path