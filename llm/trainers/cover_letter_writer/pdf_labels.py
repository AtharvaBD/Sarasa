"""Turns cover letters you corrected (PDF) into training labels.

Put each one in corrected_cover_letter/. The file name must start with the job id,
so keeping the generated name (42_Company_Title.pdf) works.

Run:  python -m llm.trainers.cover_letter_writer.pdf_labels
"""
import re
import sys
import unicodedata

from llm.trainers.common import data
from llm.trainers.cover_letter_writer.live import check
from poller import config

try:
    import pdfplumber
except ImportError:
    sys.exit("The PDF reader is missing. Run: pip install pdfplumber")

ROLE = "cover_letter_writer"
FOLDER = config.ROOT / "corrected_cover_letter"
NEEDED = 40


def read_paragraphs(path):
    """The text between 'Dear ...' and 'Sincerely', split where the vertical gap is larger."""
    lines, offset = [], 0.0
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for raw in page.extract_text_lines(x_tolerance=1.5):
                lines.append((offset + raw["top"], unicodedata.normalize("NFKC", raw["text"]).strip()))
            offset += float(page.height)
    start = next((i for i, (_, t) in enumerate(lines) if t.startswith("Dear")), None)
    end = next((i for i, (_, t) in enumerate(lines) if t.startswith("Sincerely")), None)
    if start is None or end is None or end <= start + 1:
        raise ValueError("keep the 'Dear ...' and 'Sincerely' lines around the letter")
    body = lines[start + 1:end]
    gaps = [b[0] - a[0] for a, b in zip(body, body[1:]) if b[0] - a[0] > 1]
    limit = min(gaps, default=0) * 1.3
    paragraphs = [body[0][1]]
    for (above, _), (top, text) in zip(body, body[1:]):
        if top - above > limit:
            paragraphs.append(text)
        else:
            paragraphs[-1] += " " + text
    return paragraphs


def run():
    """Save a label for every new or changed PDF. Returns how many labels you have now."""
    FOLDER.mkdir(exist_ok=True)
    examples = {e["id"]: e for e in data.logged_examples(data.spec(ROLE))}
    old = {r["id"]: r for r in data.labels(ROLE)}
    letters = {}
    for f in sorted(FOLDER.glob("*.pdf"), key=lambda p: p.stat().st_mtime):   # newest wins
        found = re.match(r"\d+", f.name)
        if not found:
            print(f"REJECTED {f.name}: the file name must start with the job id")
            continue
        letters[found[0]] = f

    for job_id, path in sorted(letters.items(), key=lambda x: int(x[0])):
        example = examples.get(f"job-{job_id}")
        if not example:
            print(f"REJECTED {path.name}: job {job_id} is not in the call log")
            continue
        guess = example["guess"] or {}
        try:
            answer = check({"paragraphs": read_paragraphs(path),
                            "suggestions": guess.get("suggestions", [])}, example["input"])
        except Exception as e:            # one bad PDF shouldn't stop the others
            print(f"REJECTED {path.name}: {str(e).replace(' (press e and remove it)', '')}")
            continue
        before = old.get(example["id"])
        if not before or before["answer"] != answer or before["input"] != example["input"]:
            data.save_label(ROLE, example, answer)
        print(f"ok       {path.name}")

    total = len(data.labels(ROLE))
    print(f"{total} of {NEEDED} corrected letters ready")
    return total


if __name__ == "__main__":
    run()