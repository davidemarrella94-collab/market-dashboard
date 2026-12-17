# Market dashboard

Static market monitor. A scheduled GitHub Actions job (`.github/workflows/refresh.yml`) runs `fetch/fetch.py`, which pulls delayed public data and writes `docs/data.json`; `docs/index.html` renders it.

- **Refresh**: every 30 minutes on weekdays (05:00-22:30 UTC), twice a day at weekends, or on demand from Actions → "Refresh market data" → Run workflow.
- **Watchlists**: edit `config/watchlists.json` (Yahoo Finance symbols). Add a list or a ticker and the next refresh picks it up.
- **Macro universe, news queries, calendar currencies**: `config/universe.json`.
- **Central banks**: static facts in `config/central_banks.json`; decision-week consensus comes from the calendar feed.
- **Status**: the Status tab of the page (and the `log` block of `docs/data.json`) shows which sources worked in the last run.

Sources: Yahoo Finance (prices, CME SOFR futures, earnings dates), CNBC quote service (government yields), ICE delayed quotes (Euribor, SONIA futures), ForexFactory weekly calendar feed, Google News and Yahoo Finance RSS. All quotes are delayed and for information only.
