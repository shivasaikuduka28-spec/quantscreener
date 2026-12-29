"""Is what the hosted app has on record true? Its saved state against prices from outside.

- the index: the opening each morning brief expected against the one that came;
- the model portfolio: every fill against that day's opening price (NSE's own file
  once it is out; until then the day's first one-minute bar), and whether the cash
  and the holdings add up;
- every closed signal: its exit against that day's open, high, low and close;
- the open and close the app works with (Yahoo's) against NSE's official ones;
- the alerts of the last days, with their text.

    python research/record.py 3      (days of alerts to print)

research.yml has fetched a copy of the state and never writes it back.
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from quantscreener.config import get_settings  # noqa: E402
from quantscreener.data import nse_equity as ne  # noqa: E402
from quantscreener.data.base import to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402

pd.set_option("display.width", 250, "display.max_columns", 40, "display.max_rows", 500, "display.max_colwidth", 60)


def block(x):
    print("```\n" + (x if isinstance(x, str) else x.to_string(index=False, float_format=lambda v: f"{v:,.2f}")) + "\n```")


def main():
    con = sqlite3.connect(get_settings().db_path)
    con.row_factory = sqlite3.Row
    kv = lambda k: next((json.loads(r["v"]) for r in con.execute("SELECT v FROM kv WHERE k=?", (k,))), None)
    d = Engine(markets="IN").desks["IN"]
    cal, now, m = d.cal, d.cal.now(), d.m
    arc, files = ne.EquityArchive(ROOT / "run" / "record_nse"), {}

    def official(day: date) -> pd.DataFrame | None:
        if day not in files:
            t = arc.fetch_day(day)
            files[day] = t.drop_duplicates("symbol").set_index("symbol") if isinstance(t, pd.DataFrame) else None
        return files[day]

    def yahoo(sym: str, interval: str, period: str) -> pd.DataFrame:
        df = to_tz(d.p.history(m.ysym(sym), interval, period), cal.tz)
        return df

    print(f"# The record at {now:%d %B %H:%M} IST\n")
    # ------------------------------------------------------------ portfolio
    b = kv("book:IN")
    if b:
        syms = list(b["holdings"])
        with ThreadPoolExecutor(6) as ex:
            day1, bars = dict(zip(syms, ex.map(lambda s: yahoo(s, "1d", "3mo"), syms))), dict(zip(syms, ex.map(lambda s: yahoo(s, "1m", "5d"), syms)))
        rows = []
        for s, h in b["holdings"].items():
            e = date.fromisoformat(h["entry_date"])
            one = bars[s][[t.date() == e for t in bars[s].index]] if len(bars[s]) else bars[s]
            whole = day1[s][[t.date() == e for t in day1[s].index]] if len(day1[s]) else day1[s]
            f, z = official(e), official(date.fromisoformat(b["marked"]))
            close = z.at[s, "close"] if z is not None and s in z.index else np.nan
            rows.append({"stock": s, "day": h["entry_date"], "filled": h["entry"], "Yahoo's open now": whole["open"].iloc[0] if len(whole) else np.nan,
                         "first minute": one.index[0].strftime("%H:%M") if len(one) else "-", "its open": one["open"].iloc[0] if len(one) else np.nan,
                         "NSE's open": f.at[s, "open"] if f is not None and s in f.index else np.nan, "paid": 1e6 * h["paid"], "value": 1e6 * h["value"], "at": "/".join(h["at"]),
                         "NSE's close": close, "worth at it": 1e6 * h["paid"] / 1.00125 * close / h["entry"]})
        t = pd.DataFrame(rows)
        t["off %"] = 100 * (t["filled"] / t["NSE's open"].fillna(t["its open"]) - 1)
        print(f"## Model portfolio: {len(syms)} held, cash {1e6 * b['cash']:,.0f} of 1,000,000, marked {b['marked']}, started {b['started']}\n")
        block(t)
        paid = sum(h["paid"] for h in b["holdings"].values())
        print(f"\nPaid {1e6 * paid:,.2f} + cash {1e6 * b['cash']:,.2f} = {1e6 * (paid + b['cash']):,.2f} (1,000,000 before the first sale). Costs so far: {1e6 * sum(h['paid'] * (1 - 1 / (1 + 0.00125)) for h in b['holdings'].values()):,.0f}.")
        print(f"\nWorth {1e6 * sum(h['value'] for h in b['holdings'].values()):,.2f} by the app's prices, {t['worth at it'].sum():,.2f} by NSE's closes of {b['marked']} (no split or dividend since the purchase).")
        print(f"\nValue by day: {b['nav'][-6:]}\n\nOrders: for {b['orders']['for']}, pending {b['orders']['pending']}, done {b['orders'].get('done')}, not filled "
              f"{[x['symbol'] for x in b['orders']['buy'] if not x.get('filled')]}\n")

    # ------------------------------------------------------------ index: the open the morning brief expected
    ix = to_tz(d.p.history(m.index_symbol, "1d", "3mo"), cal.tz)
    ix.index = [t.date() for t in ix.index]
    first = to_tz(d.p.history(m.index_symbol, "1m", "5d"), cal.tz)
    rows = []

    def nse_index(day: date) -> str:
        """Open and close in NSE's index file of that day."""
        try:
            r = httpx.get(f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{day:%d%m%Y}.csv", headers=ne.HEADERS, timeout=30, follow_redirects=True)
            t = pd.read_csv(io.BytesIO(r.content))
            t.columns = [c.strip() for c in t.columns]
            x = t.loc[t["Index Name"].str.strip() == "Nifty 50"].iloc[0]
            return f"{float(x['Open Index Value']):,.2f} / {float(x['Closing Index Value']):,.2f}"
        except Exception as e:  # noqa: BLE001 - not out yet, or a holiday
            return type(e).__name__
    for r in con.execute("SELECT created, title, body FROM alerts WHERE kind='brief' AND key LIKE 'IN:%' ORDER BY id"):
        day, said = date.fromisoformat(r["created"][:10]), re.search(r"Likely open ([\d,]+) \(([^)]+)\)", r["body"] or "")
        if day in ix.index:
            before = ix["close"][ix.index < day].iloc[-1]
            got = lambda k: f"{ix.at[day, k]:,.2f} ({100 * (ix.at[day, k] / before - 1):+.2f}%)"
            rows.append({"day": day.isoformat(), "brief": r["title"].split(": ", 1)[-1], "open expected": f"{said[1]} ({said[2]})" if said else "-", "open": got("open"),
                         "low": got("low"), "high": got("high"), "close, or last": got("close"), "NSE's open / close": nse_index(day),
                         "first minute's open": next((f"{o:,.2f}" for t, o in first["open"].items() if t.date() == day), "-")})
    print(f"\n## {m.index_name}: the morning briefs and what came\n")
    block(pd.DataFrame(rows[-8:]))

    # ------------------------------------------------------------ closed signals
    sig = pd.read_sql("SELECT * FROM signals WHERE market='IN' AND outcome IS NOT NULL ORDER BY exit_date, symbol", con)
    rows = []
    for _, r in sig.iterrows():
        day = date.fromisoformat(r["exit_date"])
        f = official(day)
        o = f.loc[r["symbol"]] if f is not None and r["symbol"] in f.index else None
        y = yahoo(r["symbol"], "1d", "3mo")
        y = y[[t.date() == day for t in y.index]]
        g = lambda k: float(o[k]) if o is not None else np.nan
        rows.append({"id": r["id"], "stock": r["symbol"], "signal": r["signal"], "entry day": r["entry_date"], "due": r["due_date"], "outcome": r["outcome"], "exit day": r["exit_date"],
                     "entry": r["entry"], "stop": r["stop"], "target": r["target"], "exit": r["exit"], "NSE open": g("open"), "high": g("high"), "low": g("low"), "close": g("close"),
                     "Yahoo open": y["open"].iloc[0] if len(y) else np.nan, "Yahoo close": y["close"].iloc[0] if len(y) else np.nan})
    t = pd.DataFrame(rows)
    print(f"\n## Closed signals: {len(t)}\n")
    if len(t):
        block(t)

    # ------------------------------------------------------------ Yahoo against NSE
    syms = list(m.universe)
    with ThreadPoolExecutor(6) as ex:
        hist = dict(zip(syms, ex.map(lambda s: yahoo(s, "1d", "3mo"), syms)))
    day, days = cal.previous_trading_day(now.date()), []
    if cal.is_trading_day(now.date()) and now > cal.session_close(now.date()):
        days.append(now.date())
    while len(days) < 9:
        days.append(day)
        day = cal.previous_trading_day(day)
    rows = []
    for x in days:
        f = official(x)
        if f is None:
            rows.append({"day": x.isoformat(), "stocks": 0})
            continue
        got = {}
        for s, df in hist.items():
            y = df[[t.date() == x for t in df.index]] if len(df) else df
            if len(y) and s in f.index:
                got[s] = {k: 100 * (float(y[k].iloc[0]) / float(f.at[s, k]) - 1) for k in ("open", "high", "low", "close")}
        g = pd.DataFrame(got).T
        r = {"day": x.isoformat(), "stocks": len(g)}
        for k in ("open", "close"):
            a = g[k].abs()
            r |= {f"{k} equal %": 100 * float((a < 0.01).mean()), f"{k} off, average %": float(a.mean()), f"{k} worst %": float(a.max()), f"{k} worst": a.idxmax()}
        rows.append(r)
    print("\n## Yahoo's daily bars against NSE's file\n")
    block(pd.DataFrame(rows))

    # ------------------------------------------------------------ alerts
    since = (now - timedelta(days=int(sys.argv[1]) if len(sys.argv) > 1 else 3)).replace(hour=0, minute=0).isoformat()
    print(f"\n## Alerts since {since[:10]}\n")
    for r in con.execute("SELECT * FROM alerts WHERE created>=? ORDER BY id", (since,)):
        print(f"* {r['created'][5:16]} [{r['kind']}, {r['key']}, sent to: {r['delivered'] or 'nobody'}] **{r['title']}** {' '.join((r['body'] or '').split())[:420]}")


main()
