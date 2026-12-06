"""Render SHPP pages in headless Chromium and report what the bid tables contain."""
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from crawler.shpp import pager_links, parse_tables  # noqa: E402

urls = sys.argv[1:] or ["https://shpp.rajasthan.gov.in/"]
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    for url in urls:
        page.goto(url, wait_until="networkidle", timeout=120000)
        try:
            page.wait_for_selector("table tbody tr td", timeout=60000)
        except Exception as exc:
            print(url, "no table rows:", type(exc).__name__)
        html = page.content()
        name = url.rstrip("/").rsplit("/", 1)[-1] or "home"
        (ROOT / "research" / f"shpp_rendered_{name.replace('.', '_')}.html").write_text(html, encoding="utf-8")
        rows = parse_tables(html)
        print(url, len(html), "bytes,", len(rows), "rows; pager links:", pager_links(html, url)[:8])
        for r in rows[:3]:
            print("  ", r)
        more = page.locator("a:has-text('More')")
        print("   'More' anchors:", [more.nth(i).get_attribute("href") for i in range(more.count())])
    browser.close()
