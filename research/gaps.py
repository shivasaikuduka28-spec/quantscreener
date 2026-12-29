"""Which sessions are missing from the daily prices the app works with, and why?

For every stock followed: the sessions its stored history lacks, the ones Yahoo leaves out
of an answer right now, and when its whole history was last downloaded. Then what the
screener makes of it: the gaps left once it has loaded its prices, every bar it took from
the exchange's own file, and the day's change with and without that bar.

    python research/gaps.py 15      (sessions to look back)

research.yml has fetched a copy of the state and never writes it back.
"""
from __future__ import annotations

import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from quantscreener.data.nse_equity import EquityArchive  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.equity.screener import snapshot  # noqa: E402


def main():
    back = int(sys.argv[1]) if len(sys.argv) > 1 else 15
    for mid, d in Engine(markets="IN,US").desks.items():
        m, cal, now, disk = d.m, d.cal, d.cal.now(), d.p._disk
        days, x = [], now.date()
        while len(days) < back:
            if cal.is_trading_day(x):
                days.append(x)
            x -= timedelta(days=1)
        names = {m.index_symbol: m.index_symbol, m.vix_symbol: m.vix_symbol, **{s: m.ysym(s) for s in d.screener.universe}}

        def look(s):
            y = names[s]
            got = disk.get_frame((y, "1d"))
            mine = {t.date() for t in got[0].index} if got else set()
            raw = d.p._call(f"probe {y}", lambda: d.p._yf.Ticker(y).history(period="1mo", interval="1d", auto_adjust=True, prepost=False, keepna=True))
            has = pd.Series(dtype=float) if raw is None or raw.empty else raw["Close"]
            yahoo = {t.date(): v == v for t, v in has.items()}
            return s, got[1] if got else {}, mine, yahoo
        with ThreadPoolExecutor(6) as ex:
            res = list(ex.map(look, names))
        at = lambda ts: f"{datetime.fromtimestamp(ts, cal.tz):%d %b %H:%M}" if ts else "never"
        print(f"\n## {mid}: {len(res)} price histories, looked at {now:%d %B %H:%M}\n\n```")
        rows = [{"session": day, "missing here": sum(day not in mine for _, _, mine, _ in res), "left out by Yahoo": sum(bool(y) and day not in y for *_, y in res),
                 "empty at Yahoo": sum(y.get(day) is False for *_, y in res), "no answer": sum(not y for *_, y in res)} for day in days]
        print(pd.DataFrame(rows).to_string(index=False) + "\n```\n")
        for s, meta, mine, y in res:
            gone = [f"{day:%d %b}{'' if day in y else ' (left out by Yahoo)'}{' (empty at Yahoo)' if y.get(day) is False else ''}" for day in days[1:] if day not in mine and mine and day > min(mine)]
            if gone:
                print(f"* {s}: {', '.join(gone)}; last updated {at(meta.get('fetched'))}, whole history of {at(meta.get('full'))}")
        full = Counter(f"{datetime.fromtimestamp(meta['full'], cal.tz):%d %b}" for _, meta, *_ in res if meta.get("full"))
        print(f"\nWhole histories downloaded on: {dict(sorted(full.items()))}")

        if d.ranker:  # the runner keeps NSE's files where the studies want them, and lacks the last days
            d.ranker.dir = ROOT / "run" / "nse_history"
            EquityArchive(d.ranker.dir).update(days[-1], days[1])
        t0 = time.time()
        with_file, _, mkt = d.screener.load()
        took, d.screener.day_source = time.time() - t0, None
        without = d.screener.load()[0]
        rows, left = [], []
        for s, h in with_file.items():
            have = set(h.index.date[-40:])
            left += [f"{s} {day:%d %b}" for day in days[1:] if day not in have and day > h.index[0].date()]
            for ts in h.index.difference(without[s].index):
                b = h.loc[ts]
                rows.append({"stock": s, "session": ts.date(), **{c: b[c] for c in ("open", "high", "low", "close")}, "close before": h["close"][h.index < ts].iloc[-1],
                             "last": h["close"].iloc[-1], "day's change %": 100 * snapshot(h, mkt)["day_ret"], "it said %": 100 * snapshot(without[s], mkt)["day_ret"]})
        print(f"\n### Loaded by the screener in {took:.0f}s: {len(rows)} bars from the exchange's file, still missing: {', '.join(left) or 'none'}\n")
        if rows:
            print("```\n" + pd.DataFrame(rows).to_string(index=False, float_format=lambda v: f"{v:,.2f}") + "\n```")


main()
