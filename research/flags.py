"""Which stored headlines count as good or bad news of a company, and do they deserve to?

Bad news keeps a stock off the daily picks, asks for a second look at one that is held
and sends an alert, so a headline that only sums up a year must not count as today's.
Prints every such headline of the last days, then all since the start that talk about a
longer stretch of time, with what the rules make of each.

    python research/flags.py 3      (days to print in full)

research.yml has fetched a copy of the state and never writes it back.
"""
from __future__ import annotations

import re
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.news import context as c  # noqa: E402

STRETCH = re.compile(r"\bytd\b|\byears?\b|\byrs?\b|\bmonths?\b|\bquarters?\b|\bso far\b|\b20[23]\d\b|\bannual\b|\bmonthly\b|\bsince\b|\bdecades?\b", re.I)


def main():
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    for mid, d in Engine(markets="IN,US").desks.items():
        ctx, sectors, now = d.context, d.screener.universe, d.cal.now()
        rows = []
        for it in ctx.recent():
            syms = [s for s in it["symbols"] if ctx._about(s, it, sectors)]
            sign = c.tone(it)
            if syms and sign:
                rows.append((it["published"][:16], sign, c.fresh(it) if hasattr(c, "fresh") else sign, ",".join(syms), it["title"], it["source"], it.get("scored_by")))
        since = (now - timedelta(days=days)).isoformat()
        show = lambda r: print(f"* {r[0][5:]} {r[1]:+d}{'' if r[2] == r[1] else ' -> ' + format(r[2], '+d')} [{r[3]}] {r[4][:230]} ({r[5]}{', ' + r[6] if r[6] not in (None, 'lexicon') else ''})")
        print(f"\n## {mid}: {len(rows)} headlines count since {rows[-1][0][:10] if rows else '-'}\n\n### The last {days} days\n")
        for r in rows:
            if r[0] >= since:
                show(r)
        print("\n### Those about a longer stretch of time\n")
        for r in rows:
            if STRETCH.search(c.PAPER.sub("", r[4])):
                show(r)
        print("\n### What holds stocks back now\n")
        for s, b in ctx.bad_news(list(sectors), sectors).items():
            print(f"* {s}: {b['date']} {'(' + b['sector'] + ') ' if b['sector'] else ''}{b['title'][:230]}")


main()
