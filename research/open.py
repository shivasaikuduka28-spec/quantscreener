"""What is left of the daily index forecast once the market has opened.

The forecast is made after overseas markets have moved, and the opening price
knows that too. This measures, on the live model's own inputs (ten years of
daily bars, the volatility index, overnight cues): how often the direction was
right from the last close and from the open; how well the open itself can be
foreseen; and whether anything after the open is predictable from the gap or
from the first part of the forecast. Nothing is fitted to the test period.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.features import daily_features  # noqa: E402
from quantscreener.models.backtest import walk_forward  # noqa: E402
from quantscreener.models.gap import gaps, score, walk_forward_gap  # noqa: E402

PERIODS = (("2019-22", "2019-01-01", "2022-12-31"), ("2023-26", "2023-01-01", "2026-12-31"))


def t_of(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(x.mean() / x.std(ddof=1) * np.sqrt(len(x))) if len(x) > 5 and x.std() > 0 else float("nan")


def main():
    eng = Engine(markets="IN,US")
    for mid, d in eng.desks.items():
        svc, name = d.index, d.m.index_name
        idx, vix, cues = svc._daily_inputs()
        idx = svc._complete_daily(idx)
        c, o = idx["close"], idx["open"]
        f = daily_features(idx, vix, cues, svc.cutoffs(idx.index))
        v = svc._align_daily(vix, idx.index)
        same = float((np.abs(np.log(o / c.shift())) < 1e-6).mean())
        print(f"## {name}: {len(idx)} sessions, {idx.index[0].date()} to {idx.index[-1].date()}; opens equal to the last close: {100 * same:.1f}%\n")
        print("| Horizon | Right from the last close | Right about the gap | Right from the open | ...when confident | Separate outcomes | Confident trades | A trade from the open, after costs | t | Traded from the open | from the close (not possible) |")
        print("|---|---|---|---|---|---|---|---|---|---|---|")
        frames = {}
        for h in (1, 2, 5):
            t0 = time.time()
            r = walk_forward(f, c, v, h, svc.daily_bpy, 20, min_train=500, step=63, vol_model=svc.s.daily_vol_model, open_=o)
            frames[h] = r["_frame"]
            old = walk_forward(f, c, v, h, svc.daily_bpy, 20, min_train=500, step=63, vol_model="ewma") if h == 1 else {}
            print(f"| {h} | {r['direction_hit_rate']:.3f} | {r['hit_rate_gap']:.3f} | {r['hit_rate_from_open']:.3f} | {r['confident_hit_rate_from_open']:.3f} | {r['n_separate']} | {r['trades']} | "
                  f"{r['avg_trade_pct']:+.3f}% | {r['t_trade']:+.2f} | {100 * r['strategy_total_return']:+.1f}% | {'' if not old else format(100 * old['strategy_total_return'], '+.1f') + '% (EWMA)'} |", flush=True)
            print(f"{mid} h={h} {time.time() - t0:.0f}s", file=sys.stderr)

        wf = walk_forward_gap(f, o, c)
        s = score(wf)
        print(f"\n**Foreseeing the open:** {s}\n" if s else "\n**Foreseeing the open:** not enough history\n")

        # the forecast minus the gap it expects: does what remains say anything about open to close?
        fr = frames[1].join(wf["expected"], how="inner")
        left = fr["pred_ret"] - fr["expected"]
        print("| Period | Sessions | Forecast less its gap: right from the open | correlation | Buy or short the open on it, before costs | t |\n|---|---|---|---|---|---|")
        for p, a, b in (("all", "1900", "2100"), *PERIODS):
            w = (fr.index >= pd.Timestamp(a, tz=fr.index.tz)) & (fr.index <= pd.Timestamp(b, tz=fr.index.tz))
            x, y = left[w], fr["from_open"][w]
            print(f"| {p} | {int(w.sum())} | {float((np.sign(x) == np.sign(y)).mean()):.3f} | {x.corr(y):+.3f} | {100 * float((np.sign(x) * y).mean()):+.3f}% | {t_of(np.sign(x) * y):+.2f} |")

        g = gaps(o, c)
        rest = {1: np.log(c.shift(-1) / o.shift(-1)), 2: np.log(c.shift(-2) / o.shift(-1))}
        sd = np.log(c).diff().rolling(60).std()
        z = g / sd
        print("\n| Size of the opening gap (in usual daily moves) | Sessions | Open to that close | t | Open to the next day's close | t | 2017-22 | 2023-26 |\n|---|---|---|---|---|---|---|---|")
        for lab, lo, hi in (("down over 0.75", -99, -.75), ("down 0.25 to 0.75", -.75, -.25), ("small", -.25, .25), ("up 0.25 to 0.75", .25, .75), ("up over 0.75", .75, 99)):
            w = (z > lo) & (z <= hi)
            a, b = rest[1][w].dropna(), rest[2][w].dropna()
            cut = pd.Timestamp("2023-01-01", tz=a.index.tz)
            print(f"| {lab} | {len(a)} | {100 * a.mean():+.3f}% | {t_of(a):+.2f} | {100 * b.mean():+.3f}% | {t_of(b):+.2f} | {100 * a[a.index < cut].mean():+.3f}% | {100 * a[a.index >= cut].mean():+.3f}% |")
        print()


if __name__ == "__main__":
    main()
