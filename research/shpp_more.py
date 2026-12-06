"""Inspect SHPP's full bid list (/advance-search) in headless Chromium: tabs, page size, pagination."""
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from crawler.shpp import parse_tables  # noqa: E402

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto("https://shpp.rajasthan.gov.in/advance-search?tab=bids", wait_until="networkidle", timeout=120000)
    page.wait_for_selector("table tbody tr td", timeout=60000)
    page.evaluate("document.querySelectorAll('app-welcome-popup').forEach((e) => e.remove())")
    print("direct ?tab=bids rows:", len(parse_tables(page.content())))
    pag = page.locator(".pagination").first
    print("pagination html:", re.sub(r' _ngcontent-[^ >]+|<!--.*?-->', '', pag.evaluate("e => e.outerHTML"), flags=re.S)[:1500])
    print("tabs:", [t.inner_text() for t in page.locator(".tab-item").all()])
    page.select_option("#recordsPerPageSelect", label="100")
    page.wait_for_timeout(2000)
    print("rows after 100/page:", len(parse_tables(page.content())))
    browser.close()
