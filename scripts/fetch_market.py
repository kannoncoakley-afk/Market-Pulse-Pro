"""Download the latest daily prices from Yahoo Finance's public chart endpoint and
write stocks.json and benchmarks.json ({rows, meta}) for the Market Pulse dashboard."""
import json, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
OUT = Path(__file__).resolve().parent.parent / "data"

SECTORS = {
 "Technology": "AAPL MSFT NVDA AVGO ORCL CRM AMD ADBE ACN CSCO INTU IBM QCOM TXN NOW AMAT INTC MU ADI PANW LRCX KLAC CRWD SNPS CDNS PLTR SMCI ARM SHOP",
 "Communication": "GOOGL META NFLX DIS CMCSA T VZ",
 "Consumer Disc.": "AMZN TSLA HD MCD LOW BKNG SBUX TJX NKE ABNB F GM UBER",
 "Financials": "BRK-B JPM V MA BAC WFC GS MS SPGI AXP BLK SCHW C MMC CB PYPL COIN",
 "Health Care": "LLY UNH JNJ ABBV MRK TMO ABT AMGN PFE ISRG GILD MDT ELV MRNA",
 "Consumer Staples": "COST PG WMT KO PEP PM",
 "Energy": "XOM CVX",
 "Industrials": "GE CAT RTX HON UNP DE LMT BA DAL",
 "Materials": "LIN",
 "Utilities": "NEE",
}
INDICES = [("^GSPC", "S&P 500"), ("^IXIC", "Nasdaq Composite"), ("^DJI", "Dow Jones"), ("^RUT", "Russell 2000"), ("^VIX", "VIX (volatility)")]
SECTOR_ETFS = [("XLK", "Technology"), ("XLC", "Communication"), ("XLY", "Consumer Disc."), ("XLF", "Financials"),
               ("XLV", "Health Care"), ("XLP", "Consumer Staples"), ("XLE", "Energy"), ("XLI", "Industrials"),
               ("XLB", "Materials"), ("XLU", "Utilities"), ("XLRE", "Real Estate")]

def fetch(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=3mo&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                res = json.load(r)["chart"]["result"][0]
            break
        except Exception as e:
            if attempt == 2:
                print("skip", sym, e, file=sys.stderr); return None
            time.sleep(1 + attempt)
    m, q = res["meta"], res["indicators"]["quote"][0]
    pts = [(t, c, v, h, l) for t, c, v, h, l in zip(res["timestamp"], q["close"], q["volume"], q["high"], q["low"]) if c is not None]
    if len(pts) < 22:
        return None
    t, c, v, h, l = zip(*pts)
    last, prev = c[-1], c[-2]
    avg_vol = sum(v[-21:-1]) / 20 if all(v[-21:-1]) else None
    return {
        "symbol": sym, "name": m.get("shortName") or m.get("longName") or sym,
        "session": datetime.fromtimestamp(t[-1], timezone.utc).strftime("%Y-%m-%d"),
        "price": round(last, 2), "prev_close": round(prev, 2),
        "change": round(last - prev, 2), "change_pct": round((last / prev - 1) * 100, 2),
        "change_5d_pct": round((last / c[-6] - 1) * 100, 2),
        "change_1m_pct": round((last / c[-22] - 1) * 100, 2),
        "day_high": round(h[-1], 2), "day_low": round(l[-1], 2),
        "high_52w": m.get("fiftyTwoWeekHigh"), "low_52w": m.get("fiftyTwoWeekLow"),
        "volume": v[-1], "avg_volume_20d": round(avg_vol) if avg_vol else None,
        "rel_volume": round(v[-1] / avg_vol, 2) if avg_vol and v[-1] else None,
        "avg_dollar_volume_20d": round(sum(cc * vv for cc, vv in zip(c[-21:-1], v[-21:-1])) / 20) if avg_vol else None,
        "spark": [round(x, 2) for x in c[-22:]],
    }

def run(pairs):
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(lambda p: (p, fetch(p[0])), pairs))

code = open(__file__).read()
now = datetime.now(timezone.utc).isoformat(timespec="seconds")
meta = [{"label": "fetch_market.py", "value": code, "type": "code", "lang": "python"},
        {"label": "Input", "value": "Yahoo Finance chart API, daily bars, range=3mo"},
        {"label": "Fetched at", "value": now}]

stock_pairs = [(s, sec) for sec, syms in SECTORS.items() for s in syms.split()]
stocks = []
for (sym, sec), r in run(stock_pairs):
    if r: stocks.append({**r, "sector": sec})
bench = []
for (sym, label), r in run(INDICES):
    if r: bench.append({**r, "kind": "index", "label": label})
for (sym, label), r in run(SECTOR_ETFS):
    if r: bench.append({**r, "kind": "sector", "label": label})

if len(stocks) < 50 or len(bench) < 10:
    sys.exit(f"Only got {len(stocks)} stocks / {len(bench)} benchmarks; keeping the old data.")

json.dump({"rows": stocks, "meta": meta}, open(OUT / "stocks.json", "w"), allow_nan=False)
json.dump({"rows": bench, "meta": meta}, open(OUT / "benchmarks.json", "w"), allow_nan=False)
print(len(stocks), "stocks,", len(bench), "benchmarks; sessions:", sorted({r["session"] for r in stocks + bench}))
