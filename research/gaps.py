"""Which sessions are missing from the daily prices the app works with, and why?

For every stock followed: the sessions its stored history lacks, the ones Yahoo leaves out
of an answer right now, and when its whole history was last downloaded.

    python research/gaps.py 15      (sessions to look back)

research.yml has fetched a copy of the state and never writes it back.
"""
from __future__ import annotations

import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from quantscreener.engine import Engine  # noqa: E402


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


main()
