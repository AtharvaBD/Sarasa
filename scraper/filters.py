"""Title filter: keep internships and co-ops, drop anything that matches an exclude pattern."""
import re


class TitleFilter:
    def __init__(self, include, exclude):
        self.include = [re.compile(p, re.I) for p in include]
        self.exclude = [re.compile(p, re.I) for p in exclude]

    def ok(self, title):
        title = title or ""
        return (any(r.search(title) for r in self.include)
                and not any(r.search(title) for r in self.exclude))