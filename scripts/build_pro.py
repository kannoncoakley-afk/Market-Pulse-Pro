"""Build the Market Pulse Pro data file (pro/data/pro.json).

Reads the tracked universe (symbols and sectors) from data/stocks.json, downloads ~2 years of daily
prices from Yahoo Finance's public chart endpoint, scores every stock and runs the walk-forward test.
Run from anywhere: python scripts/build_pro.py
"""
import json, math, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
universe = {r["symbol"]: r["sector"] for r in json.load(open(ROOT / "data" / "stocks.json"))["rows"]}

# Scoring model
# Market Pulse Pro scoring model (price-based preview).
#
# Scores each stock 0-100 from three sub-scores, each a percentile rank within the tracked universe:
#   Momentum (40%)      - 12-month return excluding the last month, 6-month and 3-month returns
#   Trend (30%)         - position vs 50/200-day averages, 200-day slope, distance from 52-week high
#   Risk-adjusted (30%) - 6-month return per unit of volatility, low volatility, shallow drawdown
# A short-term "overextended" penalty applies when RSI-14 is above 80.
#
# Also runs a walk-forward test: every 21 trading days, buy the 10 top-scored stocks (equal weight)
# using only data available that day, hold 21 days, compare with SPY.

def fetch(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=2y&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for a in range(3):
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                res = json.load(r)["chart"]["result"][0]
            break
        except Exception as e:
            if a == 2: print("skip", sym, e, file=sys.stderr); return sym, None
            time.sleep(1 + a)
    q = res["indicators"]["quote"][0]
    adj = res["indicators"].get("adjclose", [{}])[0].get("adjclose") or q["close"]
    rows = [(t, c, v) for t, c, v in zip(res["timestamp"], adj, q["volume"]) if c is not None]
    return sym, {"name": res["meta"].get("shortName") or sym, "t": [r[0] for r in rows], "c": [r[1] for r in rows], "v": [r[2] or 0 for r in rows]}


syms_in = list(universe) + ["SPY"]
with ThreadPoolExecutor(8) as ex:
    H = {}
    for sym, d in ex.map(fetch, syms_in):
        if d: H[sym] = {**d, "sector": universe.get(sym, "Benchmark")}
if "SPY" not in H or len(H) < 60:
    sys.exit(f"Only downloaded {len(H)} symbols; keeping the old Pro data.")
spy = H.pop("SPY")
syms = sorted(H)
N = len(spy["t"])
for s in syms:  # align on SPY dates
    d = H[s]
    m = dict(zip(d["t"], d["c"]))
    last = None
    d["ca"] = []
    for t in spy["t"]:
        last = m.get(t, last)
        d["ca"].append(last)

day = lambda i: datetime.fromtimestamp(spy["t"][i], timezone.utc).strftime("%Y-%m-%d")


def pct_rank(values):
    """Percentile rank 0-100 (None stays None)."""
    ok = sorted(v for v in values if v is not None)
    n = len(ok)
    out = []
    for v in values:
        if v is None or n < 2:
            out.append(None)
            continue
        below = sum(1 for x in ok if x < v)
        equal = sum(1 for x in ok if x == v)
        out.append(100 * (below + (equal - 1) / 2) / (n - 1))
    return out


def sma(c, i, n):
    return sum(c[i - n + 1:i + 1]) / n


def rsi(c, i, n=14):
    gains = losses = 0.0
    for k in range(i - n + 1, i + 1):
        ch = c[k] - c[k - 1]
        gains += max(ch, 0); losses += max(-ch, 0)
    return 100.0 if losses == 0 else 100 - 100 / (1 + gains / losses)


def factors(c, i):
    if i < 252 or any(x is None for x in c[i - 252:i + 1]):
        return None
    rets = [c[k] / c[k - 1] - 1 for k in range(i - 125, i + 1)]
    mean = sum(rets) / len(rets)
    vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) * math.sqrt(252)
    window = c[i - 125:i + 1]
    peak, dd = window[0], 0.0
    for x in window:
        peak = max(peak, x); dd = min(dd, x / peak - 1)
    s50, s200, s200_prev = sma(c, i, 50), sma(c, i, 200), sma(c, i - 21, 200)
    return {
        "mom_12_1": c[i - 21] / c[i - 252] - 1,
        "mom_6": c[i] / c[i - 126] - 1,
        "mom_3": c[i] / c[i - 63] - 1,
        "ret_1m": c[i] / c[i - 21] - 1,
        "ret_12m": c[i] / c[i - 252] - 1,
        "above_50": c[i] > s50,
        "above_200": c[i] > s200,
        "golden": s50 > s200,
        "rising_200": s200 > s200_prev,
        "from_high": c[i] / max(c[i - 251:i + 1]) - 1,
        "vol": vol,
        "risk_adj": (c[i] / c[i - 126] - 1) / vol if vol else 0,
        "max_dd_6m": dd,
        "rsi": rsi(c, i),
        "sma50": s50, "sma200": s200,
    }


def score_all(i):
    F = {s: factors(H[s]["ca"], i) for s in syms}
    live = [s for s in syms if F[s]]
    col = lambda k, sign=1: pct_rank([sign * F[s][k] for s in live])
    m12, m6, m3 = col("mom_12_1"), col("mom_6"), col("mom_3")
    fh, ra, lv, dd = col("from_high"), col("risk_adj"), col("vol", -1), col("max_dd_6m")
    out = {}
    for j, s in enumerate(live):
        f = F[s]
        momentum = (m12[j] + m6[j] + m3[j]) / 3
        trend_pts = 25 * (f["above_50"] + f["above_200"] + f["golden"] + f["rising_200"])
        trend = 0.6 * trend_pts + 0.4 * fh[j]
        risk = 0.5 * ra[j] + 0.25 * lv[j] + 0.25 * dd[j]
        total = 0.4 * momentum + 0.3 * trend + 0.3 * risk - (5 if f["rsi"] > 80 else 0)
        out[s] = {"score": max(0, min(100, total)), "momentum": momentum, "trend": trend, "risk": risk, "f": f,
                  "ranks": {"mom_12_1": m12[j], "mom_6": m6[j], "vol_low": lv[j], "risk_adj": ra[j]}}
    return out


def rating(x):
    return "Strong" if x >= 80 else "Positive" if x >= 60 else "Neutral" if x >= 40 else "Weak" if x >= 20 else "Very weak"


def reasons(s, r):
    f, rk = r["f"], r["ranks"]
    pos, neg = [], []
    p = lambda x: f"{x * 100:+.0f}%"
    if rk["mom_12_1"] >= 70:
        pos.append(f"Strong 12-month run ({p(f['ret_12m'])}), better than {rk['mom_12_1']:.0f}% of tracked stocks")
    elif rk["mom_12_1"] <= 30:
        neg.append(f"Weak 12-month performance ({p(f['ret_12m'])}), trailing {100 - rk['mom_12_1']:.0f}% of tracked stocks")
    if f["mom_3"] > 0.10:
        pos.append(f"Accelerating lately: {p(f['mom_3'])} over 3 months")
    elif f["mom_3"] < -0.10:
        neg.append(f"Falling lately: {p(f['mom_3'])} over 3 months")
    if f["above_50"] and f["above_200"] and f["golden"]:
        pos.append("Uptrend intact: above its 50- and 200-day averages, with the 50-day above the 200-day")
    elif not f["above_200"]:
        neg.append("Below its 200-day average, a common sign of a downtrend")
    elif not f["above_50"]:
        neg.append("Slipped below its 50-day average, short-term trend has weakened")
    if f["from_high"] > -0.05:
        pos.append(f"Trading within {abs(f['from_high']) * 100:.0f}% of its 52-week high")
    elif f["from_high"] < -0.25:
        neg.append(f"{abs(f['from_high']) * 100:.0f}% below its 52-week high")
    if rk["vol_low"] >= 70:
        pos.append(f"Steadier than most: {f['vol'] * 100:.0f}% annualized volatility")
    elif rk["vol_low"] <= 20:
        neg.append(f"Very volatile: {f['vol'] * 100:.0f}% annualized, expect big swings")
    if f["max_dd_6m"] < -0.30:
        neg.append(f"Fell as much as {abs(f['max_dd_6m']) * 100:.0f}% from a peak in the last 6 months")
    if f["rsi"] > 80:
        neg.append(f"Short-term overextended (RSI {f['rsi']:.0f}); pullbacks are common from here")
    elif f["rsi"] < 30:
        neg.append(f"Short-term oversold (RSI {f['rsi']:.0f})")
    return pos, neg


# ---------------- current scores ----------------
last = N - 1
cur = score_all(last)
ranked = sorted(cur, key=lambda s: -cur[s]["score"])

# score history every 5 trading days over the last ~6 months, for each stock
hist_idx = list(range(last - 125, last + 1, 5))
if hist_idx[-1] != last:
    hist_idx.append(last)
score_hist = {s: [] for s in syms}
for i in hist_idx:
    sc = score_all(i)
    for s in sc:
        score_hist[s].append([day(i), round(sc[s]["score"], 1)])

stocks = []
for rank, s in enumerate(ranked, 1):
    r, d = cur[s], H[s]
    pos, neg = reasons(s, r)
    f = r["f"]
    c = d["ca"]
    stocks.append({
        "symbol": s, "name": d["name"], "sector": d["sector"], "rank": rank,
        "score": round(r["score"]), "rating": rating(r["score"]),
        "momentum": round(r["momentum"]), "trend": round(r["trend"]), "risk": round(r["risk"]),
        "price": round(c[last], 2), "ret_1m_pct": round(f["ret_1m"] * 100, 1), "ret_3m_pct": round(f["mom_3"] * 100, 1),
        "ret_6m_pct": round(f["mom_6"] * 100, 1), "ret_12m_pct": round(f["ret_12m"] * 100, 1),
        "from_high_pct": round(f["from_high"] * 100, 1), "volatility_pct": round(f["vol"] * 100, 1),
        "max_drawdown_6m_pct": round(f["max_dd_6m"] * 100, 1), "rsi": round(f["rsi"]),
        "above_50": f["above_50"], "above_200": f["above_200"],
        "sma50": round(f["sma50"], 2), "sma200": round(f["sma200"], 2),
        "positives": pos, "risks": neg,
        "prices": [[day(i), round(c[i], 2)] for i in range(last - 251, last + 1)],
        "score_history": score_hist[s],
    })

# ---------------- walk-forward test ----------------
periods, eq_model, eq_spy, eq_univ = [], 1.0, 1.0, 1.0
curve = [[day(252), 100.0, 100.0, 100.0]]
i = 252
while i + 21 <= last:
    sc = score_all(i)
    picks = sorted(sc, key=lambda s: -sc[s]["score"])[:10]
    j = i + 21
    rets = {s: H[s]["ca"][j] / H[s]["ca"][i] - 1 for s in sc}
    r_model = sum(rets[s] for s in picks) / len(picks)
    r_univ = sum(rets.values()) / len(rets)
    r_spy = spy["c"][j] / spy["c"][i] - 1
    eq_model *= 1 + r_model; eq_spy *= 1 + r_spy; eq_univ *= 1 + r_univ
    periods.append({"start": day(i), "end": day(j), "picks": picks,
                    "best": max(picks, key=lambda s: rets[s]), "worst": min(picks, key=lambda s: rets[s]),
                    "model_pct": round(r_model * 100, 2), "spy_pct": round(r_spy * 100, 2), "universe_pct": round(r_univ * 100, 2)})
    curve.append([day(j), round(eq_model * 100, 2), round(eq_spy * 100, 2), round(eq_univ * 100, 2)])
    i = j

wins = sum(p["model_pct"] > p["spy_pct"] for p in periods)
out = {
    "asof": day(last),
    "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    "universe": len(cur),
    "weights": {"momentum": 0.4, "trend": 0.3, "risk": 0.3},
    "stocks": stocks,
    "backtest": {
        "periods": periods, "curve": curve,
        "model_total_pct": round((eq_model - 1) * 100, 1), "spy_total_pct": round((eq_spy - 1) * 100, 1),
        "universe_total_pct": round((eq_univ - 1) * 100, 1), "months_beat_spy": wins, "months": len(periods),
    },
}
(ROOT / "pro" / "data").mkdir(parents=True, exist_ok=True)
json.dump(out, open(ROOT / "pro" / "data" / "pro.json", "w"), allow_nan=False)
print("as of", out["asof"], "| top 10:", [(s["symbol"], s["score"]) for s in stocks[:10]])
print("backtest:", {k: v for k, v in out["backtest"].items() if k not in ("periods", "curve")})
