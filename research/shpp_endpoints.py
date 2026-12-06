"""List URL-like strings and bid-table API hints in SHPP's Angular bundle (research/shpp_main.js)."""
import re
import sys
from pathlib import Path

src = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent / "shpp_main.js").read_text(encoding="utf-8", errors="replace")
quoted = set(re.findall(r"[\"'`]((?:https?://|/)[A-Za-z0-9_\-./{}$:?=&]{3,150})[\"'`]", src))
print("URL-like strings:")
for u in sorted(quoted):
    print(" ", u)
print("\nAPI bases:")
for m in re.finditer(r"var (\w*base\w*)\s*=\s*([^;]{0,200});", src):
    print(" ", m.group(1), "=", m.group(2))
print("\nAPI endpoints:")
for m in re.finditer(r"return `\$\{(\w+)\}(/[^`]+)`", src):
    print(" ", m.group(1), m.group(2))
for name in sys.argv[2:]:
    print(f"\nUses of {name}:")
    for m in list(re.finditer(name, src))[:6]:
        print("  ...", src[max(0, m.start() - 400):m.end() + 400].replace("\n", " "))
print("\nContext around bid words:")
for word in ("latestBid", "LatestBid", "latest-bid", "cancel", "corrigend", "apiUrl", "baseUrl", "environment"):
    for m in list(re.finditer(word, src))[:3]:
        print(f"[{word}]", src[max(0, m.start() - 150):m.end() + 150].replace("\n", " "))
