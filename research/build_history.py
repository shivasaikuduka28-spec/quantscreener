"""Download NSE's daily equity files and check the adjusted history against
Yahoo and against known splits and bonuses. `build_history.py 2012` starts in 2012."""
from __future__ import annotations

import io
import os
import sys
import time
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pd.set_option("display.width", 220, "display.max_columns", 30, "display.max_rows", 200)

from quantscreener.data import nse_equity as ne  # noqa: E402

start = date(int(sys.argv[1]) if len(sys.argv) > 1 else 2012, 1, 1)
root = os.environ.get("HISTORY_DIR", "run/nse_history")
arc = ne.EquityArchive(root)
t0 = time.time()
print("# NSE price history\n\n```")
n = arc.update(start, workers=8, log_fn=print)
print(f"{n} sessions downloaded in {time.time() - t0:.0f}s, {arc.downloaded} files; {len(arc.failures)} failures {arc.failures[:8]}")
isin = arc.isins(start)
rename, funds = ne.companies(isin)
print(f"ISIN files: {isin['date'].nunique()} months, {isin['symbol'].nunique()} symbols, {len(funds)} funds, {len(rename)} renamed companies")
print("renames, e.g.:", {k: rename[k] for k in ("ZOMATO", "MCDOWELL-N", "L&TFH", "SRTRANSFIN", "TATAMOTORS", "MINDTREE", "INFOSYSTCH", "HDFC", "ADANITRANS") if k in rename},
      list(rename.items())[-12:])
t0 = time.time()
lg = arc.long(start)
print(f"long table {lg.shape} in {time.time() - t0:.0f}s, memory {lg.memory_usage(deep=True).sum() / 1e6:.0f} MB")
print("sessions a year:", lg.groupby(lg["date"].dt.year)["date"].nunique().to_dict())
print("symbols a year:", lg.groupby(lg["date"].dt.year)["symbol"].nunique().to_dict())
print("delivery on file, share of rows by year:", (lg["delivery"].notna().groupby(lg["date"].dt.year).mean()).round(2).to_dict())
t0 = time.time()
p = ne.panels(lg, rename, funds)
print(f"panels {p['close'].shape} in {time.time() - t0:.0f}s")
f = p["factor"]
ev = f[f != 1].stack()
print(f"adjustments: {len(ev)}; sizes:", ev.describe(percentiles=[.05, .25, .5, .75, .95]).round(3).to_dict())
for sym in ("RELIANCE", "HDFCBANK", "INFY", "BOSCHLTD", "KOTAKBANK", "SBIN", "BAJFINANCE", "ITC", "TATASTEEL", "NESTLEIND", "WIPRO", "VEDL"):
    if sym in f:
        e = f[sym][f[sym] != 1]
        print(f"  {sym}: " + ", ".join(f"{d.date()} x{v:.4f}" for d, v in e.items()))
r = np.log(p["close"]).diff()
print("largest adjusted one-day moves in liquid stocks (data errors would show here):")
u = ne.liquid_universe(p, 300)
big = r.where(u.notna()).stack()
print(big[big.abs() > 0.35].sort_values().rename("log move").to_string()[:3500])
print("universe size by year:", u.notna().sum(axis=1).groupby(u.index.year).mean().round(0).to_dict())
last = {s: d for s, d in p["close"].apply(lambda c: c.last_valid_index()).items()}
ever = u.columns[u.notna().any()]
gone = [s for s in ever if last[s] < p["close"].index[-1] - pd.Timedelta(days=30)]
print(f"{len(ever)} stocks were ever in the liquid 300; {len(gone)} no longer trade: {gone[:80]}")

import yfinance as yf  # noqa: E402

rows = []
for sym in ("RELIANCE", "HDFCBANK", "SBIN", "AXISBANK", "INFY", "TCS", "ITC", "TATASTEEL", "BAJFINANCE", "BOSCHLTD", "PNB", "DIXON"):
    try:
        y = yf.Ticker(sym + ".NS").history(period="10y", auto_adjust=False)
        y.index = pd.DatetimeIndex([d.date() for d in y.index])
        j = pd.concat([p["close"][sym], y["Close"]], axis=1, keys=["nse", "yahoo"]).dropna()
        a = np.log(j).diff().dropna()
        d = (a["nse"] - a["yahoo"]).abs()
        rows.append({"symbol": sym, "days": len(j), "corr of daily returns": a.corr().iloc[0, 1], "days off by >0.5%": int((d > 0.005).sum()),
                     "worst day": str(d.idxmax().date()), "worst gap %": 100 * d.max(),
                     "total move nse/yahoo": (j["nse"].iloc[-1] / j["nse"].iloc[0]) / (j["yahoo"].iloc[-1] / j["yahoo"].iloc[0])})
    except Exception as e:
        rows.append({"symbol": sym, "error": str(e)[:80]})
print(pd.DataFrame(rows).to_string(index=False))
print("```")

print("\n## NSE's 2027 holidays\n\n```")
import httpx  # noqa: E402

c = httpx.Client(headers=ne.HEADERS, timeout=30, follow_redirects=True)
for u_ in ("https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf", "https://nsearchives.nseindia.com/content/circulars/FAOP78112.pdf"):
    try:
        raw = c.get(u_).content
        try:
            from pypdf import PdfReader
        except ImportError:
            import subprocess
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", "pypdf"], check=True)
            from pypdf import PdfReader
        print(u_, len(raw), "bytes")
        print("\n".join(pg.extract_text() for pg in PdfReader(io.BytesIO(raw)).pages)[:3800])
    except Exception as e:
        print(u_, type(e).__name__, e)
try:
    j = c.get("https://www.nseindia.com/api/holiday-master?type=trading").json()
    print("API, equity segment:", [(x["tradingDate"], x["description"]) for x in j.get("CM", [])])
except Exception as e:
    print("holiday api", type(e).__name__, e)
print("```")
