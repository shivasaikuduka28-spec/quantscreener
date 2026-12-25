"""At the open or at the close?

The Nifty has earned its return between a close and the next open, and lost a
little from open to close. If stocks do the same, whoever buys near the close
instead of at the open pays less, and whoever sells at the open gets more.
Measured on NSE's files: the average stock, the stocks of each label, the
stocks the model portfolio bought and sold, and the portfolio itself with its
orders filled at the open (as it runs now), at the close, or one of each.
NSE's close is a price people can get: orders in the last half hour average it.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import strategy as st  # noqa: E402
from quantscreener.equity import factors as fx  # noqa: E402
from quantscreener.equity import ranking as rk  # noqa: E402

PERIODS = {**st.PERIODS, "2016-26": (2016, 2026)}


def t_of(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(x.mean() / x.std(ddof=1) * np.sqrt(len(x))) if len(x) > 5 and x.std() > 0 else float("nan")


def inputs() -> dict:
    """Prices, ranks and waits of the app's book, as in strategy.py."""
    p, u, ind, results = st.load()
    ever = u.columns[u.notna().any()]
    p, u = {k: v[ever] for k, v in p.items()}, u[ever]
    C, idx = p["close"], p["close"].index
    cl = C.ffill()
    feats = fx.features(p, ind, u)
    dates = idx[260::st.STEP]
    at = idx.get_indexer(dates)
    F = {k: fx.ranks(v.loc[dates], u.loc[dates]).to_numpy() for k, v in feats.items() if k in rk.STEADY + rk.MOMENTUM}
    E = rk.pct_rank(np.where(u.loc[dates].notna().to_numpy() & (dates.year >= (2020 if st.DEMO else 2016))[:, None], rk.composite(F)["rank"], np.nan))
    x = fx.surprises(p, -feats["low_beta"], u)
    ear = fx.results_moves(x, results)
    fell = x["fell"].rolling(rk.FELL_SESSIONS, min_periods=1).max().fillna(0).astype(bool).loc[dates].to_numpy()
    waits = fell | (ear.ffill(limit=rk.RESULTS_SESSIONS) <= -st.BIG_MOVE).loc[dates].to_numpy()
    O, H, L = (p[k].to_numpy() for k in ("open", "high", "low"))
    return {"C": C, "u": u, "idx": idx, "dates": dates, "at": at, "E": E, "waits": waits, "px": (O, H, L, cl.to_numpy()),
            "group": [ind.get(s, s) for s in C.columns]}


def main():
    t0 = time.time()
    x = inputs()
    C, u, idx, dates, at, E, waits, group, px = (x[k] for k in ("C", "u", "idx", "dates", "at", "E", "waits", "group", "px"))
    O, H, L, Ca = px
    print(f"scores {time.time() - t0:.0f}s", file=sys.stderr, flush=True)

    Cr = C.to_numpy()
    prev = np.vstack([np.full((1, Ca.shape[1]), np.nan), Ca[:-1]])
    night, day = np.clip(O / prev - 1, -.2, .2), np.clip(Cr / O - 1, -.2, .2)
    Ed = pd.DataFrame(E, index=dates, columns=C.columns).reindex(idx).ffill(limit=st.STEP).shift().to_numpy()  # known the evening before
    inside, big = u.shift().notna().to_numpy(), (u.shift() <= 100).to_numpy()
    years = idx.year.to_numpy()
    groups = {"every stock": inside & np.isfinite(Ed), "the 100 most traded": big & np.isfinite(Ed), "top 10% (the buy list)": Ed > .9, "70 to 90 (Hold)": (Ed > .7) & (Ed <= .9), "bottom 30% (Avoid)": Ed <= .3}
    print("# At the open or at the close?\n\n| Stocks | Period | Last close to the open, a day | t | Open to close, a day | t |\n|---|---|---|---|---|---|")
    for name, k in groups.items():
        a = pd.DataFrame({"n": np.nanmean(np.where(k, night, np.nan), axis=1), "d": np.nanmean(np.where(k, day, np.nan), axis=1)})
        for label, (y0, y1) in PERIODS.items():
            w = a[(years >= y0) & (years <= y1)].dropna()
            if len(w) > 50:
                print(f"| {name} | {label} | {100 * w['n'].mean():+.3f}% | {t_of(w['n']):+.1f} | {100 * w['d'].mean():+.3f}% | {t_of(w['d']):+.1f} |")

    navs, deals = {}, {}
    for name, (sell, buy) in {"both at the open (now)": (O, O), "both at the close": (Cr, Cr), "buys at the close, sales at the open": (O, Cr), "buys at the open, sales at the close": (Cr, O)}.items():
        navs[name], deals[name] = st.book(E, at, (sell, H, L, Ca), group, block=waits, buy_at=buy)
    trades = deals["both at the open (now)"]
    print("\n| On the day of the order | Period | Orders | Open to that close | t (by day) | To the next open | To the next close |\n|---|---|---|---|---|---|---|")
    T = len(idx)
    for what, orders in {"bought": [(a, j) for a, _, j, _, _ in trades], "sold": [(z, j) for _, z, j, _, why in trades if why == "rank"]}.items():
        for label, (y0, y1) in PERIODS.items():
            g = [(t, j) for t, j in orders if y0 <= years[t] <= y1 and t + 1 < T]
            if len(g) < 20:
                continue
            t, j = np.array(g).T
            d0, d1, d2 = day[t, j], O[t + 1, j] / O[t, j] - 1, Ca[t + 1, j] / O[t, j] - 1
            print(f"| {what} | {label} | {len(g)} | {100 * np.nanmean(d0):+.2f}% | {t_of(pd.Series(d0).groupby(t).mean()):+.1f} | {100 * np.nanmean(d1):+.2f}% | {100 * np.nanmean(d2):+.2f}% |")
    print("\n| The model portfolio, orders filled | Period | A year | Volatility | Worst fall | Profitable trades |\n|---|---|---|---|---|---|")
    for name, nav in navs.items():
        r = pd.Series(nav, index=idx).dropna()
        for label, (y0, y1) in PERIODS.items():
            k = r[(r.index.year >= y0) & (r.index.year <= y1)]
            if len(k) < 120:
                continue
            c = k.pct_change().dropna()
            v = np.array([v for s, _, _, v, _ in deals[name] if y0 <= idx[s].year <= y1])
            print(f"| {name} | {label} | {100 * ((k.iloc[-1] / k.iloc[0]) ** (250 / len(c)) - 1):+.1f}% | {100 * c.std() * 250 ** .5:.1f}% | {100 * (k / k.cummax() - 1).min():.1f}% | {100 * (v > 0).mean():.1f}% |")
    print(f"\nFinished in {time.time() - t0:.0f}s.")


if __name__ == "__main__":
    main()
