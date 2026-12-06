"""HTML to plain text."""
import html
import html.parser
import re


class _Text(html.parser.HTMLParser):
    BREAK = {"p", "br", "li", "div", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "ul", "ol"}
    SKIP = {"script", "style"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BREAK:
            self.out.append("\n")
        if tag == "li":
            self.out.append("- ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(raw, unescape_first=False):
    """unescape_first: Greenhouse sends its HTML escaped (&lt;div&gt;), so unescape it once first."""
    raw = raw or ""
    if unescape_first:
        raw = html.unescape(raw)
    parser = _Text()
    parser.feed(raw)
    text = re.sub(r"[ \t\r\f]+", " ", "".join(parser.out))
    return re.sub(r"\n\s*\n+", "\n", text).strip()