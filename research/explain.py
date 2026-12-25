"""What the page says moved the market and a group of stocks, on the headlines the hosted app has stored.

For the days the index moved most: every headline about the whole market, and the one chosen as the
reason. For each stock of the group: its big days next to the market and its own kind, and what was
reported. Nothing is written back to the app's state.

    python research/explain.py banks
"""
from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener import followup  # noqa: E402
from quantscreener.data.base import to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.news.context import MARKET, PAPER, group_members  # noqa: E402


def main(which: str):
    d = Engine(markets="IN").desks["IN"]
    ctx, sectors = d.context, d.screener.universe
    idx = to_tz(d.p.history(d.m.index_symbol, "1d", "3mo"), d.cal.tz)["close"].dropna()
    whole = idx.to_frame("index").set_axis([ts.date() for ts in idx.index])
    days = sorted(followup.big_days(whole, n=12, least=0.004)["index"])
    said, r = ctx.market_days(days), whole["index"].pct_change()
    print(f"{len(ctx.recent())} stored headlines, the oldest of {min(x['published'] for x in ctx.recent())[:10]}\n\n## The {d.m.index_name}'s big days")
    for a, b, way in days:
        print(f"\n**{b}: {100 * r[followup.date.fromisoformat(b)]:+.1f}%**, chosen: {(said.get(b) or {}).get('title', 'none')}")
        every = [x for x in ctx.recent() if x["published"][:10] == b and MARKET["IN"].search(PAPER.sub("", x["title"]))]
        for x in every[:22]:
            print(f"* {x['published'][5:16]} {x['source']}: {x['title'][:170]}")
    syms = sorted(set().union(*(who for g, who in group_members(sectors).items() if which in g.lower())))
    with ThreadPoolExecutor(6) as ex:
        px = {s: to_tz(df, d.cal.tz) for s, df in zip(syms, ex.map(lambda s: d.p.history(d.m.ysym(s), "1d", "3mo"), syms)) if df is not None and len(df)}
    closes = followup.closes_frame(px)
    big = followup.big_days(closes, n=12)
    ev, groups = ctx.events(syms, sectors, n=3, around=big), followup.groups_of([{"symbol": s, "industry": None, "sector": sectors[s]} for s in syms])
    for g in sorted({g for x in ctx.recent() for g in x["groups"] if which in g.lower()}):
        print(f"\n## Every headline about {g}")
        for x in [x for x in ctx.recent() if g in x["groups"]][:70]:
            print(f"* {x['published'][5:16]} {x['source']}: {x['title'][:180]}")
    print(f"\n## {which}: {len(syms)} stocks")
    for s in syms:
        print(f"\n**{s}** ({groups.get(s)})")
        for a, b, way in sorted(big.get(s, [])):
            a_, b_ = (followup.date.fromisoformat(x) for x in (a, b))
            m, g = followup.index_move(whole["index"], a_, b_), followup.group_move(closes, groups, s, a_, b_)
            print(f"* {b}: {100 * (closes[s][b_] / closes[s][a_] - 1):+.1f}% (market {100 * (m or 0):+.1f}, its kind {100 * (g or 0):+.1f})")
            for e in ev.get(s, []):
                if ctx._on(e, a, b):
                    print(f"  * {e['when'][5:16]} {e['kind']}, {e['source']}: {e['title'][:200]}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "banks")
