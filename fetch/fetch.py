"""Market dashboard fetcher.

Pulls delayed public data and writes docs/data.json for the static page.
Every source is isolated: a failure is recorded in the `log` block of the
output and the rest still publishes. Nothing here is investment advice.
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import re
import time
import traceback
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config"
OUT = ROOT / "docs" / "data.json"
DATA = ROOT / "data"
DATA.mkdir(exist_ok=True)

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}
NOW = dt.datetime.now(dt.timezone.utc)
TODAY = NOW.date()
LOG: list[dict] = []


def load(name):
    return json.loads((CFG / name).read_text())


def step(name, fn, default):
    """Run one source; never let it break the run."""
    t0 = time.time()
    try:
        res = fn()
        n = len(res) if hasattr(res, "__len__") else 1
        LOG.append({"source": name, "ok": n > 0, "n": n, "ms": int((time.time() - t0) * 1000), "error": "" if n else "empty result"})
        return res
    except Exception as e:  # noqa: BLE001
        LOG.append({"source": name, "ok": False, "n": 0, "ms": int((time.time() - t0) * 1000),
                    "error": f"{type(e).__name__}: {e}"[:400], "trace": traceback.format_exc()[-600:]})
        return default


def get(url, **kw):
    r = requests.get(url, headers={**UA, **kw.pop("headers", {})}, timeout=kw.pop("timeout", 20), **kw)
    r.raise_for_status()
    return r


def rnd(x, n=4):
    try:
        if x is None or x != x:  # NaN
            return None
        return round(float(x), n)
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- prices (Yahoo)
def yahoo_quotes(tickers: list[str]) -> dict[str, dict]:
    import yfinance as yf

    out: dict[str, dict] = {}
    df = yf.download(tickers, period="1y", interval="1d", group_by="ticker", auto_adjust=False,
                     threads=True, progress=False)
    year_start = dt.date(TODAY.year, 1, 1)
    for t in tickers:
        try:
            s = (df[t]["Close"] if len(tickers) > 1 else df["Close"]).dropna()
            if len(s) < 2:
                continue
            last, prev = float(s.iloc[-1]), float(s.iloc[-2])

            def chg(k):
                return rnd((last / float(s.iloc[-1 - k]) - 1) * 100, 2) if len(s) > k else None

            prior_year = s[s.index.date < year_start]
            out[t] = {
                "last": rnd(last), "prev": rnd(prev), "d1": rnd((last / prev - 1) * 100, 2), "w1": chg(5), "m1": chg(21),
                "ytd": rnd((last / float(prior_year.iloc[-1]) - 1) * 100, 2) if len(prior_year) else None,
                "asof": s.index[-1].strftime("%Y-%m-%d"),
                "spark": [rnd(v) for v in s.iloc[-30:].tolist()],
            }
        except Exception:  # noqa: BLE001
            continue
    return out


# ---------------------------------------------------------------- yields (CNBC)
YIELD_SYMS = {
    "USD": {"2Y": "US2Y", "5Y": "US5Y", "10Y": "US10Y", "30Y": "US30Y"},
    "EUR": {"2Y": "DE2Y-DE", "5Y": "DE5Y-DE", "10Y": "DE10Y-DE", "30Y": "DE30Y-DE"},
    "GBP": {"2Y": "UK2Y-GB", "5Y": "UK5Y-GB", "10Y": "UK10Y-GB", "30Y": "UK30Y-GB"},
}
TENORS = ["2Y", "5Y", "10Y", "30Y"]


def pct(v):
    return rnd(str(v).replace("%", "").replace(",", "").strip(), 3)


def cnbc_yields() -> list[dict]:
    syms = [s for m in YIELD_SYMS.values() for s in m.values()]
    url = ("https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?symbols=" + "|".join(syms) +
           "&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json&events=1")
    q = get(url).json()["FormattedQuoteResult"]["FormattedQuote"]
    by = {x.get("symbol"): x for x in q}
    rows = []
    for ccy, m in YIELD_SYMS.items():
        for tenor, sym in m.items():
            x = by.get(sym)
            if not x:
                continue
            last, prev = pct(x.get("last")), pct(x.get("previous_day_closing"))
            if last is None:
                continue
            rows.append({"ccy": ccy, "tenor": tenor, "yield": last, "prev": prev,
                         "d_bp": rnd((last - prev) * 100, 1) if prev is not None else None,
                         "asof": x.get("last_time") or "", "src": "CNBC " + sym})
    return rows


def rates_with_history(rows: list[dict]) -> list[dict]:
    """Keep our own daily history so week-ago levels come from the same source."""
    path = DATA / "rates_history.csv"
    hist: dict[tuple[str, str, str], float] = {}
    if path.exists():
        for r in csv.DictReader(path.open()):
            hist[(r["date"], r["ccy"], r["tenor"])] = float(r["yield"])
    for r in rows:
        hist[(TODAY.isoformat(), r["ccy"], r["tenor"])] = r["yield"]
    cutoff = (TODAY - dt.timedelta(days=400)).isoformat()
    hist = {k: v for k, v in hist.items() if k[0] >= cutoff}
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "ccy", "tenor", "yield"])
        for (d, c, t), v in sorted(hist.items()):
            w.writerow([d, c, t, v])
    target = (TODAY - dt.timedelta(days=7)).isoformat()
    for r in rows:
        past = sorted(d for (d, c, t) in hist if c == r["ccy"] and t == r["tenor"] and d <= target)
        if past and past[-1] >= (TODAY - dt.timedelta(days=12)).isoformat():
            r["wk_ago"] = hist[(past[-1], r["ccy"], r["tenor"])]
            r["wk_ago_date"] = past[-1]
            r["w_bp"] = rnd((r["yield"] - r["wk_ago"]) * 100, 1)
        else:
            r["wk_ago"] = r["wk_ago_date"] = r["w_bp"] = None
    if any(r["w_bp"] is None for r in rows):
        try:
            seed = tv_week_seed()
            for r in rows:
                if r["w_bp"] is None and (r["ccy"], r["tenor"]) in seed:
                    r["w_bp"] = seed[(r["ccy"], r["tenor"])]
                    r["wk_ago"] = rnd(r["yield"] - r["w_bp"] / 100, 3)
                    r["wk_ago_date"] = "TradingView weekly change"
            LOG.append({"source": "  Week-ago yields seed (TradingView)", "ok": True, "n": len(seed), "ms": 0, "error": "used until own history is a week old"})
        except Exception as e:  # noqa: BLE001
            LOG.append({"source": "  Week-ago yields seed (TradingView)", "ok": False, "n": 0, "ms": 0, "error": str(e)[:300]})
    return rows


def spreads(rows: list[dict]) -> list[dict]:
    y = {(r["ccy"], r["tenor"]): r for r in rows}

    def sp(name, a, b):
        ra, rb = y.get(a), y.get(b)
        if not ra or not rb:
            return None
        now = (ra["yield"] - rb["yield"]) * 100
        prev = (ra["prev"] - rb["prev"]) * 100 if ra.get("prev") is not None and rb.get("prev") is not None else None
        wk = (ra["wk_ago"] - rb["wk_ago"]) * 100 if ra.get("wk_ago") is not None and rb.get("wk_ago") is not None else None
        return {"name": name, "bp": rnd(now, 1), "d_bp": rnd(now - prev, 1) if prev is not None else None,
                "w_bp": rnd(now - wk, 1) if wk is not None else None}

    out = []
    for c, lab in (("USD", "UST"), ("EUR", "Bund"), ("GBP", "Gilt")):
        out += [sp(f"{lab} 2s10s", (c, "10Y"), (c, "2Y")), sp(f"{lab} 5s30s", (c, "30Y"), (c, "5Y")), sp(f"{lab} 2s30s", (c, "30Y"), (c, "2Y"))]
    for t in TENORS:
        out += [sp(f"UST-Bund {t}", ("USD", t), ("EUR", t)), sp(f"Gilt-Bund {t}", ("GBP", t), ("EUR", t)), sp(f"UST-Gilt {t}", ("USD", t), ("GBP", t))]
    return [s for s in out if s]


# ---------------------------------------------------------------- TradingView scanner (delayed)
def tv_scan(tickers: list[str], columns: list[str]) -> dict[str, dict]:
    r = requests.post("https://scanner.tradingview.com/global/scan", json={"symbols": {"tickers": tickers}, "columns": columns},
                      headers={**UA, "Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/"}, timeout=25)
    r.raise_for_status()
    return {x["s"]: dict(zip(columns, x["d"])) for x in r.json().get("data", [])}


def tv_search(text: str) -> str:
    try:
        r = requests.get("https://symbol-search.tradingview.com/symbol_search/v3/", params={"text": text, "search_type": "futures", "lang": "en"},
                         headers={**UA, "Origin": "https://www.tradingview.com", "Referer": "https://www.tradingview.com/"}, timeout=20)
        return "; ".join(f"{x.get('prefix') or x.get('exchange')}:{x.get('symbol')} [{x.get('description')}]" for x in r.json().get("symbols", [])[:8])[:500]
    except Exception as e:  # noqa: BLE001
        return f"search failed: {e}"[:120]


TV_ROOTS = {"SOFR": ["CME:SR3"], "EURIBOR": ["ICEEUR:I", "ICEEU:I", "EUREX:FEU3"], "SONIA": ["ICEEUR:SO3", "ICEEU:SO3", "ICEEUR:SOA"]}
TV_YIELDS = {"USD": "US", "EUR": "DE", "GBP": "GB"}


def tv_strip(curve: str) -> list[dict]:
    cons = quarterly_contracts(10)
    want = {f"{root}{MONTH_CODES[m]}{y}": (root, y, m) for root in TV_ROOTS[curve] for y, m in cons}
    got = tv_scan(list(want), ["close", "change_abs", "description", "update_mode", "Perf.W"])
    by_root: dict[str, list[dict]] = {}
    for sym, d in got.items():
        root, y, m = want[sym]
        px = d.get("close")
        if not isinstance(px, (int, float)) or not 90 < px < 101:
            continue
        ch, pw = d.get("change_abs"), d.get("Perf.W")
        wk_px = px / (1 + pw / 100) if isinstance(pw, (int, float)) and pw > -50 else None  # price one week ago from the weekly % change
        by_root.setdefault(root, []).append({"curve": curve, "contract": f"{dt.date(y, m, 1):%b %y}", "sort": y * 100 + m, "price": rnd(px, 4),
                                             "implied": rnd(100 - px, 3), "d_bp": rnd(-float(ch) * 100, 1) if isinstance(ch, (int, float)) else None,
                                             "prev_implied": rnd(100 - (px - float(ch)), 3) if isinstance(ch, (int, float)) else None,
                                             "wk_implied": rnd(100 - wk_px, 3) if wk_px else None,
                                             "w_bp": rnd((wk_px - px) * 100, 1) if wk_px else None,
                                             "asof": str(d.get("update_mode") or ""), "src": f"TradingView {sym} ({d.get('description')})"})
    best = max(by_root.values(), key=len, default=[])
    if len(best) < 4:
        raise RuntimeError(f"tradingview {curve}: got {list(got)[:6]}; search: {tv_search({'SOFR': 'SR3', 'EURIBOR': 'Euribor', 'SONIA': 'SONIA'}[curve])}")
    return sorted(best, key=lambda r: r["sort"])[:9]


def tv_week_seed() -> dict[tuple[str, str], float]:
    """Week-ago yield change in bp from TradingView, used until our own history is a week old."""
    want = {f"TVC:{cc}{t[:-1].zfill(2)}Y": (ccy, t) for ccy, cc in TV_YIELDS.items() for t in TENORS}
    got = tv_scan(list(want), ["close", "Perf.W"])
    out = {}
    for sym, d in got.items():
        c, pw = d.get("close"), d.get("Perf.W")
        if isinstance(c, (int, float)) and isinstance(pw, (int, float)) and pw > -99:
            out[want[sym]] = round((c - c / (1 + pw / 100)) * 100, 1)
    if not out:
        raise RuntimeError(f"no weekly data; got {list(got)[:4]}")
    return out


# ---------------------------------------------------------------- STIR strips
MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}
MONTH_NAMES = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def quarterly_contracts(n=9):
    y, m = TODAY.year, TODAY.month
    out = []
    while len(out) < n:
        if m in MONTH_CODES:
            out.append((y, m))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


ALL_MONTHS = {c: i + 1 for i, c in enumerate("FGHJKMNQUVXZ")}
BARCHART_ROOTS = {"SOFR": "SQ", "EURIBOR": "IM", "SONIA": "J8"}
_bc = {}


def barchart_session():
    if "s" not in _bc:
        s = requests.Session()
        s.headers.update(UA)
        r = s.get("https://www.barchart.com/futures/quotes/IMH27/futures-prices", timeout=25)
        r.raise_for_status()
        tok = s.cookies.get("XSRF-TOKEN")
        if not tok:
            raise RuntimeError(f"barchart: no XSRF cookie (status {r.status_code}, cookies {list(s.cookies.keys())})")
        _bc["s"], _bc["tok"] = s, requests.utils.unquote(tok)
    return _bc["s"], _bc["tok"]


def barchart_strip(curve: str) -> list[dict]:
    """Delayed futures quotes from Barchart for one contract root."""
    root = BARCHART_ROOTS[curve]
    s, tok = barchart_session()
    r = s.get("https://www.barchart.com/proxies/core-api/v1/quotes/get",
              params={"fields": "symbol,contractName,lastPrice,priceChange,tradeTime", "list": "futures.contractInRoot", "root": root, "raw": "1"},
              headers={"x-xsrf-token": tok, "accept": "application/json", "referer": f"https://www.barchart.com/futures/quotes/{root}*0/futures-prices"}, timeout=25)
    r.raise_for_status()
    data = r.json().get("data") or []
    rows, names = [], set()
    for x in data:
        raw = x.get("raw") or x
        sym = str(raw.get("symbol", ""))
        mm = re.match(rf"{root}([FGHJKMNQUVXZ])(\d{{2}})$", sym)
        px = raw.get("lastPrice")
        if not mm or not isinstance(px, (int, float)) or not 90 < px < 101:
            continue
        mon, yr = ALL_MONTHS[mm.group(1)], 2000 + int(mm.group(2))
        if mon not in MONTH_CODES:
            continue
        names.add(str(x.get("contractName") or raw.get("contractName") or "")[:40])
        ch = raw.get("priceChange")
        rows.append({"curve": curve, "contract": f"{dt.date(yr, mon, 1):%b %y}", "sort": yr * 100 + mon, "price": rnd(px, 4),
                     "implied": rnd(100 - px, 3), "d_bp": rnd(-float(ch) * 100, 1) if isinstance(ch, (int, float)) else None,
                     "asof": str(x.get("tradeTime") or ""), "src": f"Barchart {sym}"})
    if len(rows) < 4:
        raise RuntimeError(f"barchart {root}: {len(rows)} usable of {len(data)}; sample {json.dumps(data[:1])[:300]}")
    LOG.append({"source": f"  {curve} contract check", "ok": True, "n": len(rows), "ms": 0, "error": "names: " + "; ".join(sorted(names))[:200]})
    return sorted(rows, key=lambda r: r["sort"])[:9]


def strip(curve: str) -> list[dict]:
    errs = []
    for name, fn in (("tradingview", lambda: tv_strip(curve)), ("barchart", lambda: barchart_strip(curve)), ("alt", lambda: sofr_strip() if curve == "SOFR" else ice_strip(curve))):
        try:
            rows = fn()
            if rows:
                return rows
            errs.append(f"{name}: empty")
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {type(e).__name__}: {str(e)[:350]}")
    raise RuntimeError(" || ".join(errs))


def sofr_strip() -> list[dict]:
    """3M SOFR futures (CME) from Yahoo. Contract month = start of the reference quarter."""
    cons = quarterly_contracts(10)
    ticks = {f"SR3{MONTH_CODES[m]}{str(y)[-2:]}.CME": (y, m) for y, m in cons}
    q = yahoo_quotes(list(ticks))
    rows = []
    for t, (y, m) in ticks.items():
        if t in q:
            x = q[t]
            rows.append({"curve": "SOFR", "contract": f"{dt.date(y, m, 1):%b %y}", "sort": y * 100 + m, "price": x["last"],
                         "implied": rnd(100 - x["last"], 3), "d_bp": rnd(-(x["last"] - x["prev"]) * 100, 1), "asof": x["asof"], "src": "Yahoo " + t})
    return sorted(rows, key=lambda r: r["sort"])[:9]


ICE_PRODUCTS = {
    # curve: (product page, known (productId, hubId) guesses tried first)
    "EURIBOR": ("https://www.ice.com/products/38527986/Three-Month-Euribor-Futures/data", [(15275, 17455)]),
    "SONIA": ("https://www.ice.com/products/68361266/Three-Month-SONIA-Index-Futures/data", [(20343, 23428), (20484, 23619)]),
}


def ice_strip(curve: str) -> list[dict]:
    """ICE delayed quotes (about 10 minutes late). Product ids are discovered from the product page when the guesses fail."""
    page, guesses = ICE_PRODUCTS[curve]
    tried, notes = [], []
    cands = list(guesses)
    try:
        html = get(page).text
        for a, b in re.findall(r"productId[\"'=:\s]+(\d+)[^0-9]{1,40}hubId[\"'=:\s]+(\d+)", html):
            if (int(a), int(b)) not in cands:
                cands.insert(0, (int(a), int(b)))
        notes.append(f"page ok {len(html)}b")
    except Exception as e:  # noqa: BLE001
        notes.append(f"page {type(e).__name__}: {str(e)[:80]}")
    for pid, hid in cands:
        tried.append((pid, hid))
        try:
            j = get(f"https://www.ice.com/marketdata/DelayedMarkets.shtml?getContractsAsJson=&productId={pid}&hubId={hid}",
                    headers={"Referer": page, "X-Requested-With": "XMLHttpRequest", "Accept": "application/json, text/javascript, */*; q=0.01"}).json()
        except Exception as e:  # noqa: BLE001
            notes.append(f"{pid}/{hid} {type(e).__name__}: {str(e)[:80]}")
            continue
        rows = []
        for x in j if isinstance(j, list) else []:
            strip, px = str(x.get("marketStrip", "")), x.get("lastPrice")
            mm = re.match(r"([A-Za-z]{3})\s?(\d{2})$", strip)
            if not mm or px in (None, "", 0):
                continue
            px = float(px)
            if not 90 < px < 101:  # a STIR price; anything else means the ids point at another product
                continue
            mon, yr = MONTH_NAMES.get(mm.group(1).lower()), 2000 + int(mm.group(2))
            if mon not in MONTH_CODES:
                continue
            ch = x.get("change")
            rows.append({"curve": curve, "contract": f"{dt.date(yr, mon, 1):%b %y}", "sort": yr * 100 + mon, "price": rnd(px, 4),
                         "implied": rnd(100 - px, 3), "d_bp": rnd(-float(ch) * 100, 1) if ch not in (None, "") else None,
                         "asof": str(x.get("lastTime", "")), "src": f"ICE delayed {pid}/{hid}"})
        rows = [r for r in rows if r["sort"] >= TODAY.year * 100 + TODAY.month]
        if len(rows) >= 4:
            return sorted(rows, key=lambda r: r["sort"])[:9]
        notes.append(f"{pid}/{hid} rows={len(rows)} sample={json.dumps(j)[:160] if j else 'empty'}")
    raise RuntimeError(f"no usable ICE contracts for {curve}; tried {tried}; {' | '.join(notes)}"[:900])


def strips_with_history(rows: list[dict]) -> list[dict]:
    """Daily implied-rate history per contract; once it is a week old it replaces the vendor's weekly change."""
    path = DATA / "strips_history.csv"
    hist: dict[tuple[str, str, str], float] = {}
    if path.exists():
        for r in csv.DictReader(path.open()):
            hist[(r["date"], r["curve"], r["sort"])] = float(r["implied"])
    for r in rows:
        hist[(TODAY.isoformat(), r["curve"], str(r["sort"]))] = r["implied"]
    cutoff = (TODAY - dt.timedelta(days=120)).isoformat()
    hist = {k: v for k, v in hist.items() if k[0] >= cutoff}
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "curve", "sort", "implied"])
        for (d, c, k), v in sorted(hist.items()):
            w.writerow([d, c, k, v])
    target, floor = (TODAY - dt.timedelta(days=7)).isoformat(), (TODAY - dt.timedelta(days=12)).isoformat()
    for r in rows:
        past = sorted(d for (d, c, k) in hist if c == r["curve"] and k == str(r["sort"]) and floor <= d <= target)
        if past:
            r["wk_implied"] = hist[(past[-1], r["curve"], str(r["sort"]))]
            r["w_bp"] = rnd((r["implied"] - r["wk_implied"]) * 100, 1)
            r["wk_src"] = "own history " + past[-1]
        elif r.get("wk_implied") is not None:
            r["wk_src"] = "TradingView weekly change"
    return rows


# ---------------------------------------------------------------- calendar
def ff_calendar(currencies: list[str]) -> list[dict]:
    rows = []
    for wk in ("thisweek", "nextweek"):
        try:
            j = get(f"https://nfs.faireconomy.media/ff_calendar_{wk}.json").json()
        except Exception:  # noqa: BLE001
            if wk == "thisweek":
                raise
            continue
        for e in j:
            if e.get("country") not in currencies or e.get("impact") not in ("High", "Medium"):
                continue
            rows.append({"when": e.get("date"), "ccy": e.get("country"), "event": e.get("title"), "impact": e.get("impact"),
                         "forecast": e.get("forecast") or "", "previous": e.get("previous") or "", "actual": e.get("actual") or ""})
    return sorted(rows, key=lambda r: r["when"] or "")


# ---------------------------------------------------------------- news
def rss(url: str, limit: int, max_age_h: int = 72) -> list[dict]:
    import feedparser

    d = feedparser.parse(get(url).content)
    out = []
    for e in d.entries:
        ts = e.get("published_parsed") or e.get("updated_parsed")
        when = dt.datetime(*ts[:6], tzinfo=dt.timezone.utc) if ts else None
        if when and (NOW - when).total_seconds() > max_age_h * 3600:
            continue
        title = re.sub(r"\s+", " ", e.get("title", "")).strip()
        src = (e.get("source") or {}).get("title", "") if isinstance(e.get("source"), dict) else ""
        if src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        link = e.get("link", "")
        if not title or not link.startswith("http"):
            continue
        out.append({"title": title[:220], "url": link, "source": src, "when": when.isoformat() if when else ""})
    out.sort(key=lambda x: x["when"], reverse=True)
    return out[:limit]


def gnews(q: str, limit=12, window="1d"):
    return rss("https://news.google.com/rss/search?q=" + requests.utils.quote(f"{q} when:{window}") + "&hl=en-US&gl=US&ceid=US:en", limit)


def gtopic(topic: str, limit=12):
    return rss(f"https://news.google.com/rss/headlines/section/topic/{topic}?hl=en-US&gl=US&ceid=US:en", limit, 36)


def ticker_news(tickers: dict[str, str]) -> dict[str, list[dict]]:
    """Latest headlines per watchlist name (Google News search), refreshed at most once an hour."""
    path = DATA / "ticker_news.json"
    cache = json.loads(path.read_text()) if path.exists() else {}
    fresh = cache.get("at") and (NOW - dt.datetime.fromisoformat(cache["at"])).total_seconds() < 7000
    if fresh and set(tickers) <= set(cache.get("news", {})):
        return {t: v for t, v in cache["news"].items() if t in tickers and v}
    out, errs = {}, 0
    for t, name in tickers.items():
        try:
            out[t] = gnews(f'"{name}" stock OR shares OR earnings', 4, "3d")
        except Exception:  # noqa: BLE001
            out[t] = (cache.get("news") or {}).get(t, [])
            errs += 1
            if errs > 8:
                break
        time.sleep(0.6)
    got = {t: v for t, v in out.items() if v}
    if got:
        path.write_text(json.dumps({"at": NOW.isoformat(), "news": {t: out.get(t, []) for t in tickers}}))
    return got


# ---------------------------------------------------------------- corporate events (cached daily)
def corp_events(tickers: list[str]) -> dict[str, dict]:
    import yfinance as yf

    path = DATA / "corp_cache.json"
    cache = json.loads(path.read_text()) if path.exists() else {}
    if cache.get("date") == TODAY.isoformat() and set(tickers) <= set(cache.get("events", {})):
        return cache["events"]
    ev = {}
    for t in tickers:
        try:
            c = yf.Ticker(t).calendar or {}
            e = c.get("Earnings Date") or []
            ev[t] = {"earnings": str(e[0]) if e else "", "ex_div": str(c.get("Ex-Dividend Date") or ""), "div_pay": str(c.get("Dividend Date") or "")}
        except Exception:  # noqa: BLE001
            ev[t] = {"earnings": "", "ex_div": "", "div_pay": ""}
        time.sleep(0.1)
    if any(v["earnings"] or v["ex_div"] for v in ev.values()):
        path.write_text(json.dumps({"date": TODAY.isoformat(), "events": ev}, indent=0))
    return ev


# ---------------------------------------------------------------- policy rates, automatic
POLICY_SYMS = {"fed": ["ECONOMICS:USINTR"], "ecb": ["ECONOMICS:EUDIR", "ECONOMICS:EUDFR", "ECONOMICS:EUINTR"], "boe": ["ECONOMICS:GBINTR"],
               "boj": ["ECONOMICS:JPINTR"], "snb": ["ECONOMICS:CHINTR"]}


def auto_policy_rates(banks: list[dict]) -> list[dict]:
    """Current policy rates from TradingView's economics series, so a decision shows up without anyone editing the config.
    A change against our stored history becomes the 'last move'; a meeting that passes without a change becomes a hold."""
    path = DATA / "policy_history.json"
    hist = json.loads(path.read_text()) if path.exists() else {}
    syms = [x for v in POLICY_SYMS.values() for x in v]
    got = tv_scan(syms, ["close", "description"])
    today, notes = TODAY.isoformat(), []
    for b in banks:
        sym = next((x for x in POLICY_SYMS.get(b["id"], []) if isinstance((got.get(x) or {}).get("close"), (int, float))), None)
        if not sym:
            notes.append(f"{b['id']}: no series")
            continue
        val = round(float(got[sym]["close"]), 3)
        h = hist.setdefault(b["id"], {"sym": sym, "rate": None, "last_move": b.get("last_move"), "seen": None})
        if h.get("sym") != sym:  # series changed (e.g. deposit vs refi): restart rather than invent a move
            h.update({"sym": sym, "rate": None})
        if h["rate"] is None:
            h["rate"] = val
        elif abs(val - h["rate"]) > 1e-6:
            h["last_move"] = f"{(val - h['rate']) * 100:+.0f}bp, seen {today}"
            h["rate"] = val
        else:
            passed = [m for m in (b.get("meetings") or []) if (h.get("seen") or b.get("as_of") or "") < m <= today]
            if passed and h.get("seen"):
                h["last_move"] = f"hold on {passed[-1]}"
        h["seen"] = today
        b["rate"] = f"{val - 0.25:.2f}-{val:.2f}" if b["id"] == "fed" else f"{val:.2f}"
        b["last_move"], b["as_of"], b["rate_src"] = h["last_move"], today, f"auto: {sym} ({got[sym].get('description')})"
        notes.append(f"{b['id']}={val} via {sym}")
    path.write_text(json.dumps(hist, indent=1))
    LOG.append({"source": "  Policy rates (automatic)", "ok": all("no series" not in n for n in notes), "n": len(notes), "ms": 0, "error": "; ".join(notes)[:400]})
    return banks


# ---------------------------------------------------------------- central banks
def central_banks(cfg: dict, cal: list[dict], strips: list[dict]) -> list[dict]:
    front = {}
    for curve in ("SOFR", "EURIBOR", "SONIA"):
        rows = [s for s in strips if s["curve"] == curve]
        if rows:
            front[curve] = rows
    curve_of = {"USD": "SOFR", "EUR": "EURIBOR", "GBP": "SONIA"}
    out = []
    banks = [dict(b) for b in cfg["banks"]]
    try:
        banks = auto_policy_rates(banks)
    except Exception as e:  # noqa: BLE001
        LOG.append({"source": "  Policy rates (automatic)", "ok": False, "n": 0, "ms": 0, "error": f"{type(e).__name__}: {e}"[:300]})
    for b in banks:
        row = dict(b)
        row["config_as_of"] = b.get("as_of")
        today = TODAY.isoformat()
        meetings = sorted(b.get("meetings") or [])
        row["next_meeting"] = next((m for m in meetings if m >= today), None)
        # a meeting has taken place since the rate was last checked by hand: flag it instead of showing a stale rate silently
        passed = [m for m in meetings if (b.get("as_of") or "") < m < today]
        row["stale_since"] = passed[-1] if passed else None
        # consensus for an upcoming decision in the calendar feed (forecast = consensus, previous = rate going in)
        for e in cal:
            if e["ccy"] == b["ccy"] and (e["event"] or "").strip().lower() == b["calendar_key"].lower():
                try:
                    upcoming = dt.datetime.fromisoformat(e["when"]) > NOW
                except Exception:  # noqa: BLE001
                    upcoming = False
                if upcoming:
                    row["cal_when"], row["cal_forecast"], row["cal_previous"] = e["when"], e["forecast"], e["previous"]
                break
        rows = front.get(curve_of.get(b["ccy"], ""))
        if rows:
            row["implied_first"] = rows[0]["implied"]
            row["implied_first_contract"] = rows[0]["contract"]
            pk = max(rows, key=lambda r: r["implied"])
            row["implied_peak"], row["implied_peak_contract"] = pk["implied"], pk["contract"]
            row["implied_last"] = rows[-1]["implied"]
            row["implied_last_contract"] = rows[-1]["contract"]
            row["path_bp"] = rnd((rows[-1]["implied"] - rows[0]["implied"]) * 100, 0)
        out.append(row)
    return out


# ---------------------------------------------------------------- compact digest for the written briefs
def write_digest(out: dict):
    """Plain-text digest of everything above, small enough to read in one go. The scheduled briefs are written from this file."""
    def f(v, d=2, suf=""):
        return "n/a" if v is None else f"{v:+.{d}f}{suf}"

    def px(v):
        return "n/a" if v is None else (f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.2f}" if abs(v) >= 20 else f"{v:.4f}")

    L = [f"MARKET DIGEST generated {out['generated_at']} (UTC). Delayed public quotes. d1/w1/m1/ytd are % changes; yields in %, changes in bp.", ""]
    for title, key in (("EQUITY INDICES", "indices"), ("FX", "fx"), ("COMMODITIES", "commodities")):
        L.append(f"## {title}")
        for r in out[key]:
            L.append(f"{r['name']}{' [' + r['region'] + ']' if r.get('region') else ''}: {px(r['last'])} d1 {f(r['d1'], 2, '%')} w1 {f(r['w1'], 2, '%')} m1 {f(r['m1'], 2, '%')} ytd {f(r['ytd'], 2, '%')} (as of {r['asof']})")
        L.append("")
    L.append("## GOVERNMENT YIELDS (USD=UST, EUR=Bund, GBP=Gilt)")
    for r in out["rates"]:
        L.append(f"{r['ccy']} {r['tenor']}: {r['yield']:.3f} d {f(r['d_bp'], 1, 'bp')} w {f(r['w_bp'], 1, 'bp')}")
    L += ["", "## SPREADS (bp)"] + [f"{x['name']}: {x['bp']:.1f} d {f(x['d_bp'], 1)} w {f(x['w_bp'], 1)}" for x in out["spreads"]]
    L += ["", "## 3M FUTURES STRIPS (implied rate %, d and w in bp of implied rate)"]
    for x in out["strips"]:
        L.append(f"{x['curve']} {x['contract']}: {x['implied']:.3f} d {f(x.get('d_bp'), 1)} w {f(x.get('w_bp'), 1)}")
    L += ["", "## CENTRAL BANKS (policy rate and last move are entered by hand, date checked shown per bank; consensus only when a decision is upcoming this week)"]
    for b in out["cbanks"]:
        L.append(f"{b['name']}: rate {b.get('rate') or 'n/a'} (checked {b.get('config_as_of')}{'; MEETING ON ' + b['stale_since'] + ' NOT YET REFLECTED, verify' if b.get('stale_since') else ''}); last move {b.get('last_move') or 'n/a'}; next meeting {b.get('cal_when') or b.get('next_meeting') or 'n/a'}; "
                 f"consensus {b.get('cal_forecast') or 'n/a'}; going in {b.get('cal_previous') or 'n/a'}; front implied {b.get('implied_first', 'n/a')} ({b.get('implied_first_contract', '')}); "
                 f"peak implied {b.get('implied_peak', 'n/a')} ({b.get('implied_peak_contract', '')})")
    lo, hi = (NOW - dt.timedelta(hours=14)).isoformat(), (NOW + dt.timedelta(hours=40)).isoformat()
    L += ["", "## CALENDAR (previous 14h to next 40h; times as given by the feed with UTC offset; the feed has NO actual values)"]
    for e in out["calendar"]:
        try:
            when = dt.datetime.fromisoformat(e["when"]).astimezone(dt.timezone.utc).isoformat()
        except Exception:  # noqa: BLE001
            continue
        if lo <= when <= hi:
            L.append(f"{e['when']} {e['ccy']} [{e['impact']}] {e['event']}: consensus {e['forecast'] or 'n/a'}, previous {e['previous'] or 'n/a'}")
    for key, title in (("fed", "FED OFFICIALS"), ("ecb", "ECB OFFICIALS"), ("boe", "BOE OFFICIALS"), ("geopolitics", "GEOPOLITICS"), ("world", "WORLD"), ("business", "BUSINESS")):
        L += ["", f"## HEADLINES: {title}"] + [f"- {n['title']} ({n['source']}, {n['when'][:16]}) {n['url']}" for n in (out["news"].get(key) or [])[:9]]
    rows = [dict(r, list=l["name"]) for l in out["watchlists"] for r in l["rows"] if r.get("d1") is not None]
    rows.sort(key=lambda r: r["d1"])
    movers = rows[:8] + rows[-8:][::-1] if len(rows) > 16 else rows
    L += ["", "## WATCHLIST MOVERS (largest daily moves, with the latest headline)"]
    for r in movers:
        hl = (r.get("news") or [{}])[0].get("title", "")
        L.append(f"{r['name']} ({r['ticker']}, {r['list']}): {px(r['last'])} d1 {f(r['d1'], 2, '%')} w1 {f(r['w1'], 2, '%')}" + (f" | {hl}" if hl else ""))
    soon = (TODAY + dt.timedelta(days=8)).isoformat()
    ev = [f"{r['name']} ({r['ticker']}): earnings {r['earnings']}" for l in out["watchlists"] for r in l["rows"] if TODAY.isoformat() <= (r.get("earnings") or "")[:10] <= soon]
    ev += [f"{r['name']} ({r['ticker']}): ex-dividend {r['ex_div']}" for l in out["watchlists"] for r in l["rows"] if TODAY.isoformat() <= (r.get("ex_div") or "")[:10] <= soon]
    L += ["", "## WATCHLIST EVENTS NEXT 8 DAYS"] + (ev or ["none"])
    bad = [l["source"].strip() + ": " + l["error"][:80] for l in out["log"] if not l["ok"]]
    L += ["", "## DATA GAPS IN THIS RUN"] + (bad or ["none"])
    (ROOT / "docs" / "brief.txt").write_text("\n".join(L) + "\n")
    return len("\n".join(L))


# ---------------------------------------------------------------- main
def main():
    uni, wl = load("universe.json"), load("watchlists.json")
    wl_tickers = {t: n for l in wl["lists"] for t, n in l["tickers"].items()}
    macro_tickers = list(uni["fx"]) + list(uni["commodities"]) + list(uni["indices"])

    q = step("Yahoo prices: FX, commodities, indices", lambda: yahoo_quotes(macro_tickers), {})
    qw = step("Yahoo prices: watchlists", lambda: yahoo_quotes(list(wl_tickers)), {})
    fb = uni.get("tv_fallback", {})
    miss = [t for t in list(macro_tickers) + list(wl_tickers) if t not in q and t not in qw and t in fb]
    if miss:  # names Yahoo did not return: take level and changes from TradingView
        try:
            got = tv_scan([fb[t] for t in miss], ["close", "change", "Perf.W", "Perf.1M", "Perf.YTD"])
            for t in miss:
                d = got.get(fb[t])
                if d and isinstance(d.get("close"), (int, float)):
                    rec = {"last": rnd(d["close"]), "prev": None, "d1": rnd(d.get("change"), 2), "w1": rnd(d.get("Perf.W"), 2), "m1": rnd(d.get("Perf.1M"), 2),
                           "ytd": rnd(d.get("Perf.YTD"), 2), "asof": TODAY.isoformat() + " (TradingView)", "spark": []}
                    (q if t in macro_tickers else qw)[t] = rec
        except Exception as e:  # noqa: BLE001
            LOG.append({"source": "  TradingView price fallback", "ok": False, "n": 0, "ms": 0, "error": str(e)[:200]})
    missing = [t for t in macro_tickers if t not in q] + [t for t in wl_tickers if t not in qw]
    if missing:
        LOG.append({"source": "  Tickers without a price", "ok": False, "n": len(missing), "ms": 0, "error": ", ".join(missing)[:300]})

    def rows(m, extra=None):
        out = []
        for t, name in m.items():
            if t in q:
                out.append({"ticker": t, "name": name[0] if isinstance(name, list) else name,
                            **({"region": name[1]} if isinstance(name, list) else {}), **q[t]})
        return out

    rates = step("CNBC yields: UST, Bund, Gilt", cnbc_yields, [])
    rates = step("Rates history / week-ago", lambda: rates_with_history(rates), rates) if rates else rates

    strips = []
    for curve in ("SOFR", "EURIBOR", "SONIA"):
        strips += step(f"{curve} 3M futures strip", lambda curve=curve: strip(curve), [])
    strips = step("  Strip history / week-ago", lambda: strips_with_history(strips), strips) if strips else strips

    cal = step("Calendar (ForexFactory feed)", lambda: ff_calendar(uni["calendar_currencies"]), [])

    npath = DATA / "news_cache.json"
    ncache = json.loads(npath.read_text()) if npath.exists() else {}

    def cached(key, fn):
        """Google News rate-limits now and then: keep the last good headlines instead of blanking the panel."""
        try:
            res = fn()
            if res:
                ncache[key] = res
                return res
        except Exception as e:  # noqa: BLE001
            if ncache.get(key):
                LOG.append({"source": f"  News: {key} served from last good run", "ok": True, "n": len(ncache[key]), "ms": 0, "error": str(e)[:120]})
                return ncache[key]
            raise
        return ncache.get(key, [])

    news = {}
    for key, query in uni["news_queries"].items():
        news[key] = step(f"News: {key}", lambda key=key, query=query: cached(key, lambda: gnews(query)), [])
        time.sleep(0.5)
    news["world"] = step("News: world", lambda: cached("world", lambda: gtopic("WORLD")), [])
    news["business"] = step("News: business", lambda: cached("business", lambda: gtopic("BUSINESS")), [])
    npath.write_text(json.dumps(ncache))
    tnews = step("News: watchlist tickers", lambda: ticker_news(wl_tickers), {})
    events = step("Corporate events (earnings, dividends)", lambda: corp_events(list(wl_tickers)), {})

    lists = []
    for l in wl["lists"]:
        lists.append({"id": l["id"], "name": l["name"], "rows": [
            {"ticker": t, "name": n, **qw.get(t, {}), **events.get(t, {}), "news": tnews.get(t, [])} for t, n in l["tickers"].items()]})

    out = {
        "generated_at": NOW.isoformat(timespec="seconds"),
        "fx": rows(uni["fx"]), "commodities": rows(uni["commodities"]), "indices": rows(uni["indices"]),
        "rates": rates, "spreads": spreads(rates) if rates else [], "strips": strips,
        "cbanks": step("Central banks", lambda: central_banks(load("central_banks.json"), cal, strips), []),
        "calendar": cal, "news": news, "watchlists": lists, "log": LOG,
    }
    OUT.parent.mkdir(exist_ok=True)
    try:
        n = write_digest(out)
        LOG.append({"source": "Brief digest (docs/brief.txt)", "ok": True, "n": n, "ms": 0, "error": ""})
    except Exception as e:  # noqa: BLE001
        LOG.append({"source": "Brief digest (docs/brief.txt)", "ok": False, "n": 0, "ms": 0, "error": f"{type(e).__name__}: {e}"[:300]})
    OUT.write_text(json.dumps(out, separators=(",", ":"), default=str))
    ok = sum(1 for l in LOG if l["ok"])
    print(f"wrote {OUT} — {ok}/{len(LOG)} sources ok")
    for l in LOG:
        print(("OK  " if l["ok"] else "FAIL"), l["source"], l["n"], l["error"])


if __name__ == "__main__":
    main()
