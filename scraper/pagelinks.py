"""For sites without a public API: open a search results page in a browser and collect the job links.

companies.json needs: search_urls (copy the URL of your own search results page, with
"intern" typed in the site's search box) and link_regex (a piece every job link contains).
Reads only the first page of results.
"""
import re

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def _render(url):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=UA)
            page.goto(url, timeout=45000, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except Exception:
                pass
            page.wait_for_timeout(3000)
            return page.eval_on_selector_all(
                "a[href]", "els => els.map(e => [e.href, (e.innerText || '').trim()])")
        finally:
            browser.close()


def list_postings(company, title_ok):
    pattern = re.compile(company.get("link_regex", "/job"))
    seen = set()
    for url in company.get("search_urls", []):
        for href, text in _render(url):
            if href in seen or not pattern.search(href):
                continue
            title = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
            if not title or not title_ok(title):
                continue
            seen.add(href)
            yield {"company": company["name"], "title": title, "link": href,
                   "location": "", "fetch": lambda: ""}