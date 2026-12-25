"""What the page says moved the market and a group of stocks, on the headlines the hosted app has stored.

For the days the index moved most: every headline about the whole market, and the one chosen as the
reason. For each stock of the group: its big days next to the market and its own kind, and what was
reported, before and after the search for days nothing explains. And which stored headlines the matching
of names.py ties to other companies than when they were stored. Nothing is written back to the app's state.

    python research/explain.py banks
"""
from __future__ import annotations

import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener import followup  # noqa: E402
from quantscreener.data.base import to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.news.context import MARKET, PAPER, group_members  # noqa: E402
from quantscreener.news.papers import generated, newsroom, publisher  # noqa: E402


def vain(d, closes, idx, sectors, syms, groups, n=14):
    """What Google had to say on the days of these stocks for which nothing was good enough."""
    look = d.lookup
    done, look.searched = look.searched(), dict  # as if nothing had been searched yet
    left = [x for x in look.wanted(closes, idx, {s: sectors[s] for s in syms}, groups, set(syms), d.cal.now()) if x.what in closes]
    look.searched = lambda: done
    with ThreadPoolExecutor(8) as ex:
        found = list(ex.map(look.look, left))
    print(f"\n## In vain: {len(left)} days\n")
    for x, items in zip(left, found):
        mine = [i for i in items if x.what in d.news.tie(i["title"], "", i["source"]) and x.before <= f"{i['published']:%Y-%m-%d}" <= x.day]
        print(f"\n**{x.what} {x.day}: {x.size:+.1%}** (the day before {x.prior:+.1%}, the day after {x.later:+.1%}), {len(items)} found, {len(mine)} about it")
        for i in mine[:n]:
            print(f"* {i['published']:%m-%d %H:%M} {i['title'][:190]}")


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
    groups = followup.groups_of([{"symbol": s, "industry": None, "sector": sectors[s]} for s in syms])
    rows = d.store.recent_news("IN", ctx.recent()[-1]["published"])
    print("\n## The search")
    had = {r["id"] for r in ctx.recent()}
    for wave in (1, 2):
        t = time.time()
        print(f"* wave {wave}: {d.lookup.run(closes, idx, {s: sectors[s] for s in syms}, groups, set(syms), d.cal.now(), 120)} in {time.time() - t:.0f} s")
    for x in sorted((x for x in ctx.recent() if x["id"] not in had), key=lambda x: x["published"]):
        print(f"* {x['published'][5:16]} {','.join(x['symbols']) or ','.join(x['groups']) or 'market'}: {x['title'][:200]}")
    for b, e in sorted(ctx.market_days(days).items()):
        print(f"* the market on {b} ({100 * r[followup.date.fromisoformat(b)]:+.1f}%): {e['title'][:200]}")
    vain(d, closes, idx, sectors, syms, groups)
    on = ctx.on_big_days(big, sectors)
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
            for e in on.get(s, {}).get(b, []):
                print(f"  * {e['when'][5:16]} {e['kind']}, {e['source']}: {e['title'][:200]}")
            if not on.get(s, {}).get(b) and b in d.lookup.nothing_found().get(s, set()):
                print("  * searched, nothing found")
    changed = [(set(r["symbols"]) - set(new), set(new) - set(r["symbols"]), r) for r in rows for new in [d.news.retie(r)] if set(new) != set(r["symbols"])]
    print("\n## Who wrote it\n")
    for kind, named in (("newsrooms", newsroom), ("generated, left out", generated), ("others", lambda *x: not newsroom(*x) and not generated(*x))):
        c = Counter(publisher(x["title"], x["source"]) for x in rows if named(x["title"], x["source"]))
        print(f"* {kind}: {sum(c.values())}: " + ", ".join(f"{k} {v}" for k, v in c.most_common(110)))
    print("\n## Names\n")
    for s in sorted(d.m.universe):
        print(f"* {s} | {(d.m.names or {}).get(s)} | {', '.join(d.news.aliases.get(s) or [])}")
    print(f"\n## The matching: {len(changed)} of {len(rows)} stored headlines changed\n")
    for sign, at in (("no longer", 0), ("newly", 1)):
        print(f"* {sign} tied, by company: " + ", ".join(f"{s} {n}" for s, n in Counter(s for x in changed for s in x[at]).most_common(40)))
    for gone, new, r in sorted(changed, key=lambda x: (sorted(x[0] | x[1]), x[2]["title"]))[::max(len(changed) // 260, 1)]:
        print(f"* {' '.join(['-' + s for s in sorted(gone)] + ['+' + s for s in sorted(new)])} | {r['title'][:170]}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "banks")
