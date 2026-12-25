"""Does asking Google for the name in the headline find more reasons than asking for it anywhere?

For days on which a stock moved on its own: what each way of asking returns, how much of it is about the
company, and what lookup.py would keep of it.

    python research/ask.py 60
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener import followup  # noqa: E402
from quantscreener.data.base import to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.news.context import group_members  # noqa: E402


def main(n: int):
    d = Engine(markets="IN").desks["IN"]
    look, sectors = d.lookup, d.screener.universe
    idx = to_tz(d.p.history(d.m.index_symbol, "1d", "3mo"), d.cal.tz)["close"].dropna()
    banks = sorted(set().union(*(who for g, who in group_members(sectors).items() if "bank" in g.lower())))
    syms = banks + ["RELIANCE", "TITAN", "TRENT", "BEL", "ITC", "TCS", "INFY", "HAL", "LT", "ONGC", "IDEA", "PFC", "TATASTEEL", "MARUTI", "DLF", "ADANIPORTS"]
    with ThreadPoolExecutor(6) as ex:
        px = {s: to_tz(df, d.cal.tz) for s, df in zip(syms, ex.map(lambda s: d.p.history(d.m.ysym(s), "1d", "3mo"), syms)) if df is not None and len(df)}
    closes = followup.closes_frame(px)
    kinds = followup.groups_of([{"symbol": s, "industry": None, "sector": sectors.get(s)} for s in closes])
    look.searched = dict  # as if nothing had been searched yet
    days = [x for x in look.wanted(closes, idx, {s: sectors.get(s) for s in closes}, kinds, set(), d.cal.now()) if x.what in closes]
    days = days[::max(len(days) // n, 1)][:n]

    def ways(x):
        names = [a for a in look.news.aliases.get(x.what) or [] if len(a) > 2][:3] or [x.what]
        return {"anywhere": look.query(x.what),
                "in the headline": "(" + " OR ".join(f'intitle:"{a}"' for a in names) + ") (shares OR stock)",
                "in the headline, any story": "(" + " OR ".join(f'intitle:"{a}"' for a in names) + ")"}

    def ask(x, q):
        try:
            return d.news.search(q, date.fromisoformat(x.before) - timedelta(days=1), date.fromisoformat(x.day) + timedelta(days=2))
        except Exception as e:  # refused
            return e

    total: dict[str, list[int]] = {}
    for x in days:
        with ThreadPoolExecutor(3) as ex:
            got = dict(zip(ways(x), ex.map(lambda q: ask(x, q), ways(x).values())))
        print(f"\n**{x.what} {x.day}: {x.size:+.1%}**")
        for way, items in got.items():
            if isinstance(items, Exception):
                print(f"* {way}: {type(items).__name__}")
                continue
            mine = [i for i in items if x.what in d.news.tie(i["title"], "", i["source"])]
            keep = look.choose(x, items, sectors)
            t = total.setdefault(way, [0, 0, 0, 0])
            for k, v in enumerate((1, len(items), len(mine), bool(keep))):
                t[k] += v
            print(f"* {way}: {len(items)} found, {len(mine)} about it: " + (" | ".join(k["title"][:120] for k in keep) or "nothing kept"))
    print("\n## Together\n")
    for way, (k, found, mine, kept) in total.items():
        print(f"* {way}: {k} searches, {found} stories, {mine} about the company, a reason on {kept} days")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 60)
