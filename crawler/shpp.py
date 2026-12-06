"""Client for SHPP, Rajasthan's Single Holistic Procurement Portal (shpp.rajasthan.gov.in).

Mandatory for state procurement from 01.10.2026 (Finance Dept order P.3(2)Finance/SPFC/SHPP/2026);
the old eProc portal keeps only tenders published up to 30.09.2026.

SHPP is an Angular app whose bid lists come from an encrypted API, so the public list page
(/advance-search: tabs "Latest Bids", "Latest Corrigendum", "Cancelled Bids") is rendered in
headless Chromium (Playwright) and the visible tables are read, 100 rows per page. Without
Playwright the plain HTML pages are tried instead (`render: false`).
Tables are recognised by their column headings, not by layout:
  S.No. | Title | Department | UBN | Location | Category | Publish Date | Submission End Date | Published At
A bid has no public URL of its own; it is found on the portal by its UBN (Unique Bid Number), e.g.
Goods/2026-27/0095/012. Corrigenda carry the UBN plus "-Cor-0279" or "-C3418V2"; cancellations
repeat the UBN with a "Cancellation of ..." title.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from .gepnic import USER_AGENT, ListingRow, clean

log = logging.getLogger(__name__)

BASE = "https://shpp.rajasthan.gov.in"
COLUMNS = {
    "title": ("title", "bid title", "subject"),
    "department": ("department", "department name"),
    "ubn": ("ubn", "unique bid number", "bid number"),
    "location": ("location", "procuring entity", "office"),
    "category": ("category", "procurement category"),
    "published": ("publish date", "published date", "publishing date", "bid publish date"),
    "closing": ("submission end date", "bid submission end date", "end date", "closing date"),
    "published_at": ("published at",),
}
CORRIGENDUM_RE = re.compile(r"-(?:Cor-\d+|C\d+V\d+)$", re.I)
CORRIGENDUM_TITLE_RE = re.compile(r"^Corrigendum for Requisition\s+(\d+)\s*-\s*", re.I)
CANCELLED_TITLE_RE = re.compile(r"^Cancell?ation of\s+", re.I)
PAGER_RE = re.compile(r"^(?:more\.*|next|›|»|>|\d{1,3})$", re.I)
CATEGORIES = {"goods": "Goods", "services": "Services", "works": "Works"}
LIST_TABS = ("Latest Bids", "Latest Corrigendum", "Cancelled Bids")
SHOWING_RE = re.compile(r"Showing\s+([\d,]+)\s+to\s+([\d,]+)\s+of\s+([\d,]+)", re.I)


def _key(text: str) -> str:
    return re.sub(r"[^a-z ]", "", clean(text).lower()).strip()


def parse_date(value: str | None, end_of_day: bool = False) -> str | None:
    """'16-12-2026' -> '2026-12-16T00:00' ('T23:59' with end_of_day); '16-12-2026 15:00' kept; '-' -> None."""
    value = clean(value)
    for fmt in ("%d-%m-%Y %H:%M", "%d-%m-%Y %I:%M %p", "%d/%m/%Y %H:%M", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if end_of_day and "%H" not in fmt and "%I" not in fmt:
            parsed = parsed.replace(hour=23, minute=59)
        return parsed.strftime("%Y-%m-%dT%H:%M")
    return None


def parse_tables(html: str) -> list[dict]:
    """Rows of every table whose header has a UBN column, as {column: text}."""
    soup = BeautifulSoup(html, "lxml")
    rows = []
    for table in soup.find_all("table"):
        header = table.find("tr")
        if header is None:
            continue
        names = [_key(c.get_text(" ")) for c in header.find_all(["th", "td"])]
        cols = {}
        for field, aliases in COLUMNS.items():
            for i, name in enumerate(names):
                if name in aliases and i not in cols.values():
                    cols[field] = i
                    break
        if "ubn" not in cols or "title" not in cols:
            continue
        for tr in table.find_all("tr")[1:]:
            cells = [clean(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
            if len(cells) <= max(cols.values()):
                continue
            row = {field: cells[i] for field, i in cols.items()}
            if row["ubn"] and "/" in row["ubn"]:
                rows.append(row)
    return rows


def pager_links(html: str, page_url: str) -> list[str]:
    """'More...' and pagination links that stay on the portal."""
    soup = BeautifulSoup(html, "lxml")
    host = urlparse(page_url).netloc
    out = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "javascript:", "mailto:")) or not PAGER_RE.match(clean(a.get_text(" "))):
            continue
        url = urljoin(page_url, href)
        if urlparse(url).netloc == host and url not in out:
            out.append(url)
    return out


def merge_rows(rows: list[dict]) -> tuple[dict[str, dict], set[str]]:
    """Fold corrigenda into their bid (latest dates win) and collect cancelled UBNs."""
    bids: dict[str, dict] = {}
    cancelled: set[str] = set()
    corrigenda: list[dict] = []
    for row in rows:
        ubn = CORRIGENDUM_RE.sub("", row["ubn"])
        if CANCELLED_TITLE_RE.match(row["title"]):
            cancelled.add(ubn)
        elif ubn != row["ubn"] or CORRIGENDUM_TITLE_RE.match(row["title"]):
            corrigenda.append({**row, "ubn": ubn, "corrigendum": row["ubn"]})
        else:
            bids.setdefault(ubn, dict(row))
    for cor in sorted(corrigenda, key=lambda r: parse_date(r.get("published")) or ""):
        title = CORRIGENDUM_TITLE_RE.sub("", cor["title"])
        bid = bids.setdefault(cor["ubn"], {**cor, "title": title})
        bid["corrigendum"] = cor["corrigendum"]
        if parse_date(cor.get("closing")):
            bid["closing"] = cor["closing"]
    return bids, cancelled


def render_rows(base_url: str = BASE, tabs: tuple[str, ...] = LIST_TABS, max_pages: int = 30,
                timeout: int = 60) -> tuple[list[dict], dict]:
    """Read the /advance-search list tabs in headless Chromium, following the Next button."""
    from playwright.sync_api import sync_playwright

    ms = timeout * 1000
    rows: dict[tuple, dict] = {}
    stats = {"pages": 0, "tabs": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(f"{base_url.rstrip('/')}/advance-search?tab=bids", wait_until="networkidle", timeout=ms)
            page.wait_for_selector("table tbody tr td", timeout=ms)
            page.evaluate("document.querySelectorAll('app-welcome-popup').forEach((e) => e.remove())")
            for tab in tabs:
                page.locator(".tab-item", has_text=tab).first.click()
                page.wait_for_load_state("networkidle", timeout=ms)
                page.wait_for_timeout(1500)
                if page.locator("#recordsPerPageSelect").count():
                    page.select_option("#recordsPerPageSelect", label="100")
                    page.wait_for_timeout(1500)
                got, total = 0, None
                for _ in range(max_pages):
                    found = parse_tables(page.content())
                    stats["pages"] += 1
                    for row in found:
                        if (row["ubn"], row["title"]) not in rows:
                            got += 1
                        rows.setdefault((row["ubn"], row["title"]), row)
                    info = page.locator(".pagination-info")
                    m = SHOWING_RE.search(info.first.inner_text()) if info.count() else None
                    if not m:
                        break
                    shown_to, total = int(m.group(2).replace(",", "")), int(m.group(3).replace(",", ""))
                    nxt = page.locator(".pagination button:has(img[alt='Next'])")
                    if shown_to >= total or not nxt.count() or nxt.first.is_disabled():
                        break
                    before = info.first.inner_text()
                    nxt.first.click()
                    page.wait_for_function("(b) => document.querySelector('.pagination-info')?.innerText !== b",
                                           arg=before, timeout=ms)
                    page.wait_for_timeout(500)
                stats["tabs"][tab] = {"rows": got, "total": total}
                log.info("SHPP %s: %d rows (portal says %s)", tab, got, total)
        finally:
            browser.close()
    latest = stats["tabs"].get(LIST_TABS[0]) or {}
    stats["complete"] = bool(latest.get("total")) and latest["rows"] >= latest["total"]
    stats["rows"] = len(rows)
    if not rows:
        raise RuntimeError("SHPP list page rendered no bid rows (layout changed?)")
    return list(rows.values()), stats


class ShppClient:
    def __init__(self, base_url: str = BASE, delay: float = 0.5, timeout: int = 60, max_pages: int = 60,
                 list_paths: tuple[str, ...] = ("/",), render: bool = False):
        self.base_url = base_url.rstrip("/")
        self.delay, self.timeout, self.max_pages, self.list_paths = delay, timeout, max_pages, list_paths
        self.render = render
        self.request_count = 0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})

    def _get(self, url: str) -> str:
        last = None
        for attempt in range(3):
            time.sleep(self.delay)
            try:
                r = self.session.get(url, timeout=self.timeout)
                self.request_count += 1
                if r.status_code == 200:
                    return r.text
                last = f"HTTP {r.status_code}"
            except requests.RequestException as exc:
                last = f"{type(exc).__name__}: {exc}"
            log.warning("SHPP %s failed (%s)", url, last)
            time.sleep(5 * (attempt + 1))
        raise RuntimeError(f"SHPP {url} failed 3 times ({last})")

    def rows(self) -> tuple[list[dict], dict]:
        """Every bid-table row reachable from the list pages, following 'More...' and page links."""
        if self.render:
            return render_rows(self.base_url, max_pages=self.max_pages, timeout=self.timeout)
        queue = [self.base_url + p for p in self.list_paths]
        seen_urls: set[str] = set()
        rows: dict[tuple, dict] = {}
        stats = {"pages": 0, "page_errors": 0}
        while queue and stats["pages"] < self.max_pages:
            url = queue.pop(0)
            if url in seen_urls:
                continue
            seen_urls.add(url)
            try:
                html = self._get(url)
            except RuntimeError:
                if url == self.base_url + self.list_paths[0]:
                    raise
                stats["page_errors"] += 1
                continue
            found = parse_tables(html)
            stats["pages"] += 1
            if not found:
                if url == self.base_url + self.list_paths[0]:
                    raise RuntimeError("SHPP home page has no bid table (layout changed?)")
                continue
            for row in found:
                rows.setdefault((row["ubn"], row["title"]), row)
            queue += [u for u in pager_links(html, url) if u not in seen_urls]
        stats["rows"] = len(rows)
        return list(rows.values()), stats

    def bids(self) -> tuple[dict[str, dict], set[str], dict]:
        rows, stats = self.rows()
        bids, cancelled = merge_rows(rows)
        stats.update(listed=len(bids), cancelled=len(cancelled), requests=self.request_count)
        return bids, cancelled, stats


def save_snapshot(path: Path, rows: list[dict], stats: dict, fetched_at: str) -> None:
    """SHPP may refuse connections from GitHub's cloud, so it is also fetched on the owner's PC."""
    payload = {"fetched_at": fetched_at, "stats": stats,
               "rows": sorted(rows, key=lambda r: (r["ubn"], r["title"]))}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=0), encoding="utf-8")


def load_snapshot(path: Path, now: datetime, max_age_hours: float) -> tuple[list[dict], dict] | None:
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    fetched = datetime.strptime(payload["fetched_at"], "%Y-%m-%dT%H:%M")
    if (now - fetched).total_seconds() > max_age_hours * 3600:
        log.warning("SHPP snapshot from %s is older than %s hours; ignored", payload["fetched_at"], max_age_hours)
        return None
    return payload["rows"], {**payload.get("stats", {}), "fetched_at": payload["fetched_at"], "from_snapshot": True}


def to_row(bid: dict, portal_url: str = BASE) -> tuple[ListingRow, dict]:
    ubn = clean(bid["ubn"])
    title = clean(bid["title"])
    dept = clean(bid.get("department"))
    location = "" if clean(bid.get("location")) in ("", "-") else clean(bid.get("location"))
    row = ListingRow(
        tender_id=ubn, title=title, ref_no="", org_chain="||".join(x for x in (dept, location) if x),
        published=parse_date(bid.get("published")), closing=parse_date(bid.get("closing"), end_of_day=True),
        opening=None, link=portal_url, organisation=dept or location, source="shpp",
    )
    category = CATEGORIES.get(clean(bid.get("category")).lower()) or ubn.split("/")[0]
    detail = {
        "title": title,
        "tender_category": category,
        "location": location,
        "department": dept,
        "published": row.published,
        "bid_end": row.closing,
        "corrigendum": bid.get("corrigendum"),
        "published_at": clean(bid.get("published_at")),
    }
    return row, {k: v for k, v in detail.items() if v not in (None, "")}
