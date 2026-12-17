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


def cnbc_history(sym: str, days: int = 21) -> list[tuple[str, float]]:
    a = (NOW - dt.timedelta(days=days)).strftime("%Y%m%d000000")
    b = NOW.strftime("%Y%m%d235959")
    j = get(f"https://ts.cnbc.com/harmony/app/bars/{sym}/1D/{a}/{b}/adjusted/EST5EDT.json").json()
    bars = j["barData"]["priceBars"]
    return [(dt.datetime.fromtimestamp(int(x["tradeTimeinMills"]) / 1000, dt.timezone.utc).strftime("%Y-%m-%d"), float(x["close"]))
            for x in bars]


def rates_with_history(rows: list[dict]) -> list[dict]:
    """Keep our own daily history so week-ago levels come from the same source."""
    path = DATA / "rates_history.csv"
    hist: dict[tuple[str, str, str], float] = {}
    if path.exists():
        for r in csv.DictReader(path.open()):
            hist[(r["date"], r["ccy"], r["tenor"])] = float(r["yield"])
    if len({d for d, _, _ in hist}) < 6:  # bootstrap from CNBC daily bars
        for ccy, m in YIELD_SYMS.items():
            for tenor, sym in m.items():
                try:
                    for d, v in cnbc_history(sym):
                        hist.setdefault((d, ccy, tenor), v)
                except Exception as e:  # noqa: BLE001
                    LOG.append({"source": f"rates history {sym}", "ok": False, "n": 0, "ms": 0, "error": str(e)[:200]})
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
    "SONIA": ("https://www.ice.com/products/72270612/Three-Month-SONIA-Index-Futures/data", [(20343, 23428), (20484, 23619)]),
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
                    headers={"Referer": page}).json()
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
    out = {}
    for t in tickers:
        try:
            items = rss(f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={requests.utils.quote(t)}&region=US&lang=en-US", 4, 96)
            if items:
                out[t] = items
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.15)
    return out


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


# ---------------------------------------------------------------- central banks
def central_banks(cfg: dict, cal: list[dict], strips: list[dict]) -> list[dict]:
    front = {}
    for curve in ("SOFR", "EURIBOR", "SONIA"):
        rows = [s for s in strips if s["curve"] == curve]
        if rows:
            front[curve] = rows
    curve_of = {"USD": "SOFR", "EUR": "EURIBOR", "GBP": "SONIA"}
    out = []
    for b in cfg["banks"]:
        row = dict(b)
        row["config_as_of"] = cfg.get("as_of")
        # this week's decision from the calendar feed (forecast = consensus, previous = rate going in)
        for e in cal:
            if e["ccy"] == b["ccy"] and b["calendar_key"].lower() in (e["event"] or "").lower():
                row["cal_when"], row["cal_forecast"], row["cal_previous"], row["cal_actual"] = e["when"], e["forecast"], e["previous"], e["actual"]
                break
        rows = front.get(curve_of.get(b["ccy"], ""))
        if rows:
            row["implied_first"] = rows[0]["implied"]
            row["implied_first_contract"] = rows[0]["contract"]
            row["implied_peak"] = max(r["implied"] for r in rows)
            row["implied_last"] = rows[-1]["implied"]
            row["implied_last_contract"] = rows[-1]["contract"]
            row["path_bp"] = rnd((rows[-1]["implied"] - rows[0]["implied"]) * 100, 0)
        out.append(row)
    return out


# ---------------------------------------------------------------- main
def main():
    uni, wl = load("universe.json"), load("watchlists.json")
    wl_tickers = {t: n for l in wl["lists"] for t, n in l["tickers"].items()}
    macro_tickers = list(uni["fx"]) + list(uni["commodities"]) + list(uni["indices"])

    q = step("Yahoo prices: FX, commodities, indices", lambda: yahoo_quotes(macro_tickers), {})
    qw = step("Yahoo prices: watchlists", lambda: yahoo_quotes(list(wl_tickers)), {})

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
    strips += step("SOFR strip (Yahoo, CME 3M SOFR)", sofr_strip, [])
    strips += step("Euribor strip (ICE delayed)", lambda: ice_strip("EURIBOR"), [])
    strips += step("SONIA strip (ICE delayed)", lambda: ice_strip("SONIA"), [])

    cal = step("Calendar (ForexFactory feed)", lambda: ff_calendar(uni["calendar_currencies"]), [])

    news = {}
    for key, query in uni["news_queries"].items():
        news[key] = step(f"News: {key}", lambda query=query: gnews(query), [])
    news["world"] = step("News: world", lambda: gtopic("WORLD"), [])
    news["business"] = step("News: business", lambda: gtopic("BUSINESS"), [])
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
    OUT.write_text(json.dumps(out, separators=(",", ":"), default=str))
    ok = sum(1 for l in LOG if l["ok"])
    print(f"wrote {OUT} — {ok}/{len(LOG)} sources ok")
    for l in LOG:
        print(("OK  " if l["ok"] else "FAIL"), l["source"], l["n"], l["error"])


if __name__ == "__main__":
    main()
