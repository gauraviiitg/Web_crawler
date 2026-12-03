"""Turn a markdown copy of the SHPP home page (as returned by a web reader) into data/shpp_bids.json.

Used when neither this PC nor GitHub's cloud can reach shpp.rajasthan.gov.in:
  python research/import_shpp_markdown.py <page.md> "2026-12-03T14:00"
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from crawler.shpp import COLUMNS, _key, save_snapshot  # noqa: E402

src, fetched_at = Path(sys.argv[1]), sys.argv[2]
rows, cols = [], None
for line in src.read_text(encoding="utf-8").splitlines():
    if not line.startswith("|"):
        cols = None if not line.strip() else cols
        continue
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    names = [_key(c) for c in cells]
    if "ubn" in names:
        cols = {f: names.index(a) for f, aliases in COLUMNS.items() for a in aliases if a in names}
        continue
    if cols and len(cells) > max(cols.values()) and "/" in cells[cols["ubn"]]:
        rows.append({f: cells[i] for f, i in cols.items()})
save_snapshot(ROOT / "data/shpp_bids.json", rows, {"rows": len(rows), "pages": 1, "via": "web reader copy"}, fetched_at)
print(f"{len(rows)} rows -> data/shpp_bids.json")
