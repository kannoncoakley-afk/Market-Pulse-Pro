# Market Pulse

A one-page US stock market recap: index levels, market breadth, top gainers and losers,
sector performance, unusual volume, a market map and a sortable table of 98 large US stocks.

- `index.html` — the whole site (no build step).
- `index.html` — Market Pulse Pro (home page); `daily/` — daily market recap
- `data/*.json` — prices, refreshed by `scripts/fetch_market.py` (Python 3, no packages needed).
- `.github/workflows/deploy.yml` — on GitHub, downloads fresh prices every weekday after the
  close and publishes the site to GitHub Pages.

Preview locally: `python3 -m http.server 8000`, then open http://localhost:8000
(opening `index.html` directly from disk won't load the data).

Data comes from Yahoo Finance's public endpoints. For information only; not investment advice.
