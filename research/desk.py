"""Does the options desk need a view on direction?

Every NSE options file since July 2024. Each day the candidate strategies are
ranked at the real closing prices under the same forecast range, placed three
ways:
- with the model's view on direction, as the desk did until December 2026;
- its middle at the index plus interest;
- averaging what the option prices themselves put the index at by expiry
  (put-call parity). Only this one has no view on direction at all: when the
  options' level isn't the index plus interest, the second one bets on the gap.
The top pick is entered at the close after slippage and costs, and settled at
the level NSE settled that expiry at.

First run, 25 December 2026, the first two: +9.6% on the money at risk against
+14.4%, so the view was dropped, as decided before the run. The third was added
because the second bought 71 puts and 13 calls. Decided before its result was
seen: the desk uses the third whatever it earned, because a bet on direction
that nobody decided on is not an edge even if it paid.
"""
import sys
import time
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.options import backtest as obt  # noqa: E402
from quantscreener.options.bhavcopy import BhavcopyArchive, settled_at  # noqa: E402

DESKS = {"the model's direction": "model", "middle at the index plus interest": "spot", "no view: the options' own level": "market"}


def tilt(t: dict) -> str:
    n = sum((1 if g["side"] == "BUY" else -1) * (1 if g["type"] == "C" else -1) for g in t["legs"])
    s = t["strategy"]
    return "bullish" if s.startswith(("Long call", "Bull")) else "bearish" if s.startswith(("Long put", "Bear")) else "either way" if n == 0 else "mixed"


def main():
    t0 = time.time()
    svc = Engine(markets="IN").desks["IN"].index
    inputs = svc._daily_inputs()
    log = lambda m: print(f"{time.time() - t0:.0f}s {m}", file=sys.stderr, flush=True)
    res = {name: obt.run(svc, 2000, log_fn=log, inputs=inputs, centre=c, keep=0) for name, c in DESKS.items()}
    line = lambda *x: "| " + " | ".join(map(str, x)) + " |"
    print("# The options desk and direction\n\n## Expiries 1-2 sessions away\n")
    print(line("Range placed by", "Trades", "n", "Won", "P&L, ₹ a lot", "A trade", "Expected", "On the money at risk", "t") + "\n|" + "---|" * 9)
    for name, r in res.items():
        t = pd.DataFrame(r["trades"])
        t["year"], t["tilt"] = t["expiry"].str[:4], [tilt(x) for x in r["trades"]]
        t["range"] = pd.cut(t["width"], [0, .95, 1.05, 9], labels=["narrower than the options'", "about the same", "wider than the options'"]).astype(str)
        for label, g in [("all", t), *t.groupby("year"), *((f"{k} session{'s' if k > 1 else ''} before expiry", g) for k, g in t.groupby("sessions")), *t.groupby("tilt"),
                         *((f"our range {k}", g) for k, g in t.groupby("range"))]:
            st = obt._stats(g["pnl"].tolist(), g["risk"].tolist(), 365, g["expiry"].tolist())
            print(line(name, label, st["trades"], f"{100 * st['win_rate']:.1f}%", f"{st['total_pnl']:,.0f}", f"{st['avg_pnl']:,.0f}", f"{g['expected_pnl'].mean():,.0f}",
                       f"{100 * st['return_on_risk']:+.1f}%", "-" if st["t_stat"] is None else format(st["t_stat"], "+.1f")))
        any_ = r["desk_any_expiry"]
        print(line(name, "any expiry", any_["trades"], f"{100 * any_['win_rate']:.1f}%", f"{any_['total_pnl']:,.0f}", f"{any_['avg_pnl']:,.0f}", "", f"{100 * any_['return_on_risk']:+.1f}%", f"{any_['t_stat']:+.1f}"))
    g = pd.DataFrame(res["no view: the options' own level"]["trades"])
    x = g["forward_gap"].dropna()
    print(f"\nThe options' own level against the index plus interest, in points: average {x.mean():+.1f}, middle half {x.quantile(.25):+.1f} to {x.quantile(.75):+.1f}, over on {100 * (x > 0).mean():.0f}% of days; "
          f"by year {', '.join(f'{y} {v:+.1f}' for y, v in x.groupby(g['expiry'].str[:4]).mean().items())}. Our range against the options': {g['width'].median():.2f} times as wide at the median.")
    archive, official = BhavcopyArchive(svc.s.cache_dir), {ts.date(): float(c) for ts, c in inputs[0]["close"].items()}
    ends = {e: settled_at(archive.day(e), e) for e in map(date.fromisoformat, sorted({x["expiry"] for r in res.values() for x in r["trades"]}))}
    off = {e: s - official[e] for e, s in ends.items() if s and e in official}
    early = [abs(x) for e, x in off.items() if e < date(2026, 12, 7)]
    print(f"\nExpiries with a settlement level in NSE's file: {sum(s is not None for s in ends.values())} of {len(ends)}. Before 7 December 2026 it was the official close "
          f"to within {max(early, default=0):.2f} points; since then: " + ", ".join(f"{e} {ends[e]:,.2f} ({x:+.2f})" for e, x in off.items() if e >= date(2026, 12, 7)))
    for name, r in res.items():
        print(f"\n## {name}\n\n```\n{obt.text(r)}\n```")


if __name__ == "__main__":
    main()
