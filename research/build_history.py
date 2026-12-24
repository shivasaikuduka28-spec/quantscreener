"""Download NSE's daily equity files, build the adjusted price history and check
it against Yahoo. `build_history.py 2012` starts in 2012."""
from __future__ import annotations

import os
import sys
import time
from collections import Counter
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pd.set_option("display.width", 220, "display.max_columns", 30, "display.max_rows", 200)

from quantscreener.data import nse_equity as ne  # noqa: E402

start = date(int(sys.argv[1]) if len(sys.argv) > 1 else 2012, 1, 1)
arc = ne.EquityArchive(os.environ.get("HISTORY_DIR", "run/nse_history"), pause=float(os.environ.get("HISTORY_PAUSE", "1")))
t0 = time.time()
print("# NSE price history\n\n```")
n = arc.update(start, workers=8, log_fn=print)
print(f"{n} sessions downloaded in {time.time() - t0:.0f}s, {arc.downloaded} files")
acts = arc.actions(start)
kinds = Counter(k for t, f in acts[["text", "face"]].itertuples(index=False) for k, *_ in ne.parse_action(t, f))
print(f"corporate actions: {len(acts)} lines, by year {acts['date'].dt.year.value_counts().sort_index().to_dict()}; read as {dict(kinds)}")
words = acts[[not ne.parse_action(t, f) for t, f in acts[["text", "face"]].itertuples(index=False)]]["text"]
odd = words[words.str.contains(r"split|splt|bonus|rights|demerg|sub-div|consolid", case=False)]
print(f"lines about splits, bonuses, rights or demergers that were not understood: {len(odd)}", odd.value_counts().head(25).to_dict())
notes: list = []
t0 = time.time()
p, u = ne.history(arc, start, 300, notes)
C = p["close"]
print(f"history {C.shape}, {C.index[0].date()} to {C.index[-1].date()} in {time.time() - t0:.0f}s; failures {len(arc.failures)}: {arc.failures[:8]}")
print("sessions a year:", pd.Series(1, index=C.index).groupby(C.index.year).sum().to_dict())
print("universe size by year:", u.notna().sum(axis=1).groupby(u.index.year).mean().round(0).to_dict())
print("delivery share known by year:", p["delivery"].where(u.notna()).notna().sum(axis=1).groupby(u.index.year).sum().div(u.notna().sum(axis=1).groupby(u.index.year).sum()).round(2).to_dict())
last = {s: C[s].last_valid_index() for s in C}
gone = [s for s in C if last[s] < C.index[-1] - pd.Timedelta(days=30)]
print(f"{C.shape[1]} companies were ever in the liquid 300; {len(gone)} no longer trade: {' '.join(gone[:60])}")
print("adjustment events:", Counter("big (split, bonus)" if v < 0.8 else "small (dividend, rights)" if v < 1 else "up" for v in p["factor"].to_numpy()[p["factor"].to_numpy() != 1]))
print("```\n\n### Decisions about single events\n\n```")
kind = lambda s: s.split(":")[0].split(" x")[0]
print(Counter(kind(x[2]) for x in notes))
for k in ("inferred", "kept as a real move", "demerger or scheme", "ignored"):
    z = [x for x in notes if x[2].startswith(k)]
    for d, s, t in sorted(z, reverse=True)[:45]:
        print(d, s.ljust(12), t)
print("```\n\n### Largest one-day moves left, liquid stocks\n\n```")
r = np.log(C).diff()
big = r.where(u.notna()).stack()
print(big[big.abs() > 0.3].sort_values(key=lambda x: -x.abs()).rename("log move").head(60).to_string())
print("```\n\n### Against Yahoo's adjusted closes, last 10 years\n\n```")
sys.stdout.flush()

import yfinance as yf  # noqa: E402

live = [s for s in u.columns[u.iloc[-20:].notna().any()]]
rng = np.random.default_rng(3)
names = sorted(set(["RELIANCE", "HDFCBANK", "SBIN", "AXISBANK", "INFY", "TCS", "ITC", "TATASTEEL", "BAJFINANCE", "BOSCHLTD", "PNB", "DIXON", "VEDL", "NESTLEIND",
                    "JSWSTEEL", "EICHERMOT", "TMPV", "COALINDIA"]) & set(live) | set(rng.choice(live, min(42, len(live)), replace=False)))
rows, gaps = [], []
try:
    y = yf.download([s + ".NS" for s in names], period="10y", auto_adjust=True, progress=False, threads=True)["Close"]
    y.index = pd.DatetimeIndex([d.date() for d in y.index])
    for s in names:
        if s + ".NS" not in y:
            continue
        j = pd.concat([C[s], y[s + ".NS"]], axis=1, keys=["nse", "yahoo"]).dropna()
        if len(j) < 100:
            continue
        a = np.log(j).diff().dropna()
        d = (a["nse"] - a["yahoo"]).abs()
        rows.append({"symbol": s, "days": len(j), "corr of daily returns": a.corr().iloc[0, 1], "days off >0.5%": int((d > 0.005).sum()), "days off >5%": int((d > 0.05).sum()),
                     "total move nse/yahoo": (j["nse"].iloc[-1] / j["nse"].iloc[0]) / (j["yahoo"].iloc[-1] / j["yahoo"].iloc[0])})
        gaps += [(100 * v, s, str(t.date()), 100 * a["nse"][t], 100 * a["yahoo"][t], round(p["factor"][s][t], 4)) for t, v in d.nlargest(3).items() if v > 0.05]
    t = pd.DataFrame(rows).sort_values("days off >5%", ascending=False)
    print(f"{len(t)} stocks: median correlation {t['corr of daily returns'].median():.4f}, median days off by more than 0.5%: {t['days off >0.5%'].median():.0f}, "
          f"by more than 5%: {t['days off >5%'].median():.0f}; total move within 5% of Yahoo's for {100 * t['total move nse/yahoo'].sub(1).abs().lt(.05).mean():.0f}%")
    print(t.to_string(index=False))
    print("\nlargest disagreements (gap, stock, day, ours, Yahoo, our factor):")
    for g in sorted(gaps, reverse=True)[:40]:
        print("  %.1f  %s %s  %.1f  %.1f  x%s" % g)
except Exception as e:
    print("Yahoo check failed:", type(e).__name__, e)
print("```")
