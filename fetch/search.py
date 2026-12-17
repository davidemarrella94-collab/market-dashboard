"""Name search for the dashboard: resolves a company name to Yahoo Finance symbols.

Run by .github/workflows/search.yml. Reads QUERY and SEARCH_ID from the environment and
writes data/search/<id>.json, which the page polls for.
"""
import datetime as dt
import json
import os
import re
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent.parent / "data" / "search"
OUT.mkdir(parents=True, exist_ok=True)
query = (os.environ.get("QUERY") or "roche").strip()[:60]
sid = re.sub(r"[^a-z0-9]", "", (os.environ.get("SEARCH_ID") or "selftest").lower())[:24] or "selftest"

# Bloomberg-style exchange codes (OpenFIGI) -> Yahoo suffix
SUFFIX = {"US": "", "UN": "", "UW": "", "UQ": "", "UA": "", "UP": "", "GY": ".DE", "GR": ".DE", "FP": ".PA", "SW": ".SW", "SE": ".SW", "VX": ".SW",
          "LN": ".L", "IM": ".MI", "NA": ".AS", "JT": ".T", "JP": ".T", "KS": ".KS", "KQ": ".KQ", "HK": ".HK", "SM": ".MC", "SS": ".ST", "DC": ".CO",
          "BB": ".BR", "AV": ".VI", "FH": ".HE", "NO": ".OL", "AT": ".AX", "AU": ".AX", "CT": ".TO", "CN": ".TO", "TT": ".TW", "PL": ".LS", "ID": ".IR",
          "SP": ".SI", "IN": ".NS", "IS": ".NS", "IB": ".BO"}


def via_yahoo():
    import yfinance as yf

    res = []
    for q in yf.Search(query, max_results=12, news_count=0).quotes:
        if q.get("quoteType") not in ("EQUITY", "ETF", "INDEX", "FUTURE", "CURRENCY", "MUTUALFUND"):
            continue
        res.append({"symbol": q.get("symbol"), "name": q.get("longname") or q.get("shortname") or q.get("symbol"),
                    "exchange": q.get("exchDisp") or q.get("exchange") or "", "type": (q.get("typeDisp") or q.get("quoteType") or "").title()})
    return res


def via_openfigi():
    r = requests.post("https://api.openfigi.com/v3/search", json={"query": query, "securityType2": "Common Stock"}, timeout=20)
    r.raise_for_status()
    res, seen = [], set()
    for x in r.json().get("data", []):
        ex, tk = x.get("exchCode"), (x.get("ticker") or "").replace("/", "-")
        if ex not in SUFFIX or not tk:
            continue
        sym = (tk.zfill(4) if ex == "HK" and tk.isdigit() else tk.zfill(6) if ex in ("KS", "KQ") and tk.isdigit() else tk) + SUFFIX[ex]
        if sym in seen:
            continue
        seen.add(sym)
        res.append({"symbol": sym, "name": (x.get("name") or "").title(), "exchange": ex, "type": "Equity (symbol derived, check it)"})
    return res[:12]


results, source, errors = [], "", []
for name, fn in (("Yahoo Finance", via_yahoo), ("OpenFIGI", via_openfigi)):
    try:
        results = fn()
        if results:
            source = name
            break
        errors.append(f"{name}: no match")
    except Exception as e:  # noqa: BLE001
        errors.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")

(OUT / f"{sid}.json").write_text(json.dumps({"query": query, "at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                                              "source": source, "results": results, "errors": errors}, indent=1))
for old in sorted(OUT.glob("*.json"), key=lambda f: f.stat().st_mtime)[:-15]:  # keep the last 15 searches
    if old.stem != "selftest":
        old.unlink()
print(source, len(results), errors)
