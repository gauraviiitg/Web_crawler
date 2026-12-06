"""Try SHPP's public (unencrypted) report API endpoints and show the shape of their responses."""
import json
import sys

import requests

API = "https://shpp.rajasthan.gov.in/data/spppreport/api/v1"
HEADERS = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json",
           "Origin": "https://shpp.rajasthan.gov.in", "Referer": "https://shpp.rajasthan.gov.in/"}
CALLS = [(p, json.loads(b)) for p, b in zip(sys.argv[1::2], sys.argv[2::2])] or [
    ("getbidclose", {"bidTypeId": 1}), ("getbidclose", {"bidTypeId": 2}), ("getbidclose", {"bidTypeId": 3}),
    ("getbidtype", {}), ("getbidfilter", {}),
]
for path, body in CALLS:
    try:
        r = requests.post(f"{API}/{path}", json=body, headers=HEADERS, timeout=60)
        data = r.json() if "json" in r.headers.get("content-type", "") else None
    except Exception as exc:
        print(path, body, "->", type(exc).__name__, exc)
        continue
    res = (data or {}).get("result")
    print(f"{path} {body} -> HTTP {r.status_code} msgStatus={(data or {}).get('msgStatus')} "
          f"message={(data or {}).get('message')!r} result={type(res).__name__}"
          f"{f' len={len(res)}' if isinstance(res, (list, dict)) else ''}")
    sample = res[0] if isinstance(res, list) and res else res
    print("  ", json.dumps(sample, ensure_ascii=False)[:700] if data else r.text[:300])
