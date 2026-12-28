"""Which stored headlines count as good or bad news of a company, and do they deserve to?

Bad news keeps a stock off the daily picks, asks for a second look at one that is held
and sends an alert, so a headline that only sums up a year must not count as today's.
Prints every such headline of the last days, then all since the start whose verdict changes
once the words are read for the day alone and held against what the price really did.

    python research/flags.py 3      (days to print in full)

research.yml has fetched a copy of the state and never writes it back.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.news import context as c  # noqa: E402


def main():
    days, day_only = int(sys.argv[1]) if len(sys.argv) > 1 else 3, c.day_only
    for mid, d in Engine(markets="IN,US").desks.items():
        ctx, sectors, now = d.context, d.screener.universe, d.cal.now()
        prices = d.screener.load()[0]

        def most(sym: str, day: date) -> float | None:
            """What Screener.moves gave, or would have given, that day."""
            h = prices.get(sym)
            d.screener._prices = {} if h is None else {sym: h[h.index.date <= day]}
            return d.screener.moves().get(sym)

        rows = []
        for it in ctx.recent():
            syms = [s for s in it["symbols"] if ctx._about(s, it, sectors)]
            words, c.day_only = c.tone(it), lambda text: text
            whole, c.day_only = c.tone(it), day_only
            if syms and (words or whole):
                far = {s: most(s, date.fromisoformat(it["published"][:10])) for s in syms}
                rows.append((it, whole, words, {s: (c.news_of_the_day(it, m), m) for s, m in far.items()}))
        since = (now - timedelta(days=days)).isoformat()

        def show(it, whole, words, each):
            by = "; ".join(f"{s} {sign:+d}, its largest move of late {'unknown' if m is None else f'{m:.1%}'}" for s, (sign, m) in each.items())
            print(f"* {it['published'][5:16]} {whole:+d}{'' if words == whole else f' -> {words:+d}'} [{by}] {it['title'][:230]} ({it['source']}{', read by an AI' if it.get('scored_by') == 'grok' else ''})")
        print(f"\n## {mid}: {len(rows)} headlines count since {rows[-1][0]['published'][:10] if rows else '-'}\n\n### The last {days} days\n")
        for r in rows:
            if r[0]["published"] >= since:
                show(*r)
        changed = [r for r in rows if r[1] != r[2] or any(sign != r[2] for sign, _ in r[3].values())]
        print(f"\n### All {len(changed)} that change\n")
        for r in changed:
            show(*r)
        d.screener._prices = prices
        print("\n### What holds stocks back now\n")
        for s, b in ctx.bad_news(list(sectors), sectors, moves=d.screener.moves()).items():
            print(f"* {s}: {b['date']} {'(' + b['sector'] + ') ' if b['sector'] else ''}{b['title'][:230]}")


main()
