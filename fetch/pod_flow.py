"""Positioning and gamma for the index desk. Free public sources, no keys, runs inside the refresh job.

CFTC Traders in Financial Futures (weekly, public domain): net position of leveraged funds and asset managers as % of normal open interest
(median of the last 13 reports, because the quarterly roll counts expiring and new contracts together and inflates one week's figure).
SqueezeMetrics GEX (daily): only its percentile over the past year and its sign are stored, not the figures themselves.
Writes data/pod_flow.json. Each source is read once a day, retried at most once an hour, and keeps its last good value on failure."""
from __future__ import annotations

import csv
import datetime as dt
import io
import json
import statistics
import sys
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent.parent / "data" / "pod_flow.json"
CODES = {"13874A": "S&P 500", "209742": "Nasdaq 100", "239742": "Russell 2000", "124603": "Dow"}
CFTC = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
VERSION = 2  # raise it when a calculation changes, so that the same day's stored result is replaced
GEX = "https://squeezemetrics.com/monitor/static/DIX.csv"
FIELDS = ("lev_money_positions_long", "lev_money_positions_short", "asset_mgr_positions_long", "asset_mgr_positions_short", "open_interest_all")


def pctile(series, n):
    """Share of the last n values (excluding the newest) that lie below the newest, 0 to 100."""
    s = series[-n:]
    return round(100 * sum(v < s[-1] for v in s[:-1]) / (len(s) - 1)) if len(s) > n * 0.6 else None


def cftc_rows():
    r = requests.get(CFTC, params={
        "$select": "cftc_contract_market_code,report_date_as_yyyy_mm_dd," + ",".join(FIELDS),
        "$where": "cftc_contract_market_code in(" + ",".join(f"'{c}'" for c in CODES) + ")",
        "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": 175 * len(CODES)}, timeout=30)
    r.raise_for_status()
    return r.json()


def cftc(rows):
    out = {}
    for code, name in CODES.items():
        s = sorted((r for r in rows if r["cftc_contract_market_code"] == code and float(r["open_interest_all"]) > 0), key=lambda r: r["report_date_as_yyyy_mm_dd"])
        if len(s) < 6:
            continue
        oi = [float(r["open_interest_all"]) for r in s]
        base = [statistics.median(oi[max(0, i - 12):i + 1]) for i in range(len(oi))]
        days = [dt.date.fromisoformat(r["report_date_as_yyyy_mm_dd"][:10]) for r in s]
        ago = max(i for i, x in enumerate(days) if i == 0 or (days[-1] - x).days >= 26)
        d = {"date": days[-1].isoformat()}
        for key, who in (("funds", "lev_money"), ("managers", "asset_mgr")):
            n = [float(r[f"{who}_positions_long"]) - float(r[f"{who}_positions_short"]) for r in s]
            v = [100 * x / b for x, b in zip(n, base)]
            d[key] = {"contracts": round(n[-1]), "net_pct_oi": round(v[-1], 1), "chg4w": round(v[-1] - v[ago], 1), "pctile3y": pctile(v, 156)}
        out[name] = d
    if not out:
        raise ValueError("no CFTC rows")
    return out


def gamma(text):
    rows = [(r["date"], float(r["gex"])) for r in csv.DictReader(io.StringIO(text)) if r.get("gex")]
    rows.sort()
    v = [g for _, g in rows]
    if len(v) < 200:
        raise ValueError("GEX file too short")
    return {"date": rows[-1][0], "pctile1y": pctile(v, 252), "negative": v[-1] < 0}


def gamma_text():
    r = requests.get(GEX, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    return r.text


def main():
    now = dt.datetime.now(dt.timezone.utc)
    old = json.loads(OUT.read_text()) if OUT.exists() else {}
    changed = False
    for key, fn in (("cftc", lambda: cftc(cftc_rows())), ("gamma", lambda: gamma(gamma_text()))):
        st = old.setdefault(key, {})
        if st.get("v") == VERSION and (st.get("ok_on") == now.date().isoformat() or st.get("tried") == now.strftime("%Y-%m-%dT%H")):
            continue
        st["tried"], st["v"], changed = now.strftime("%Y-%m-%dT%H"), VERSION, True
        try:
            st["data"], st["ok_on"], st["error"] = fn(), now.date().isoformat(), ""
        except Exception as e:  # noqa: BLE001
            st["error"] = f"{type(e).__name__}: {e}"[:160]
        print(key, st.get("error") or "ok")
    if changed:
        OUT.write_text(json.dumps(old, indent=1) + "\n")


if __name__ == "__main__":
    sys.exit(main())
