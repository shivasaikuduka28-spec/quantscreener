"""What the model portfolio would have left after tax.

India taxes the gain on shares sold within 12 months at 20% and a later one at
12.5%, plus a 4% cess. The rule sells most stocks within a year and so pays the
higher rate every year; an index fund pays the lower one once, when it is sold.
Here the app's book (strategy.py's, trade for trade) pays each tax year's bill
on the last session of March and is sold off at the end. Losses are set off as
the law allows: short ones against any gain, long ones against long gains only,
carried forward for eight years. Left out, for the rule and for the index alike:
the first ₹1.25 lakh of long gains a year, which is free.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import strategy as st  # noqa: E402
import timing  # noqa: E402
from quantscreener import book as bk  # noqa: E402

SHORT, LONG = 0.20 * 1.04, 0.125 * 1.04
SPANS = {"2016-26": (2016, 2026), "2016-19": (2016, 2019), "2020-23": (2020, 2023), "2024-26": (2024, 2026)}


class Bill:
    """Gains and losses of a tax year, and what is owed on them."""

    def __init__(self, short=SHORT, long=LONG):
        self.rate, self.now, self.lost = {"short": short, "long": long}, {"short": 0.0, "long": 0.0}, []

    def add(self, gain: float, days: int):
        self.now["long" if days > 365 else "short"] += gain

    def close(self, year: int) -> float:
        net, self.now = self.now, {"short": 0.0, "long": 0.0}
        losses = [x for x in self.lost if year - x[0] <= 8] + [[year, k, -v] for k, v in net.items() if v < 0]
        left = {k: max(v, 0.0) for k, v in net.items()}
        for x in losses:  # oldest first
            for k in ("short", "long") if x[1] == "short" else ("long",):
                used = min(x[2], left[k])
                x[2] -= used
                left[k] -= used
        self.lost = [x for x in losses if x[2] > 1e-12]
        return sum(self.rate[k] * v for k, v in left.items())


def book(score, at, px, group, idx, block, side, bill: Bill | None = None):
    """strategy.book with the live app's settings, paying tax. Returns the value
    day by day, and what is left once everything is sold and taxed at the end."""
    O, _, _, C = px
    T, review = len(C), {int(t): i for i, t in enumerate(at)}
    first = next(int(t) for i, t in enumerate(at) if np.isfinite(score[i]).any())
    nav, cash, pos, sells, buys = np.full(T, np.nan), 1.0, {}, [], []
    nav[first] = 1.0
    bill = bill or Bill(0.0, 0.0)

    def sell(q, share, price, t):
        sh = q["sh"] * share
        q["sh"] -= sh
        got = sh * price * (1 - side)
        bill.add(got - sh * q["px"] * (1 + side), (idx[t] - idx[q["t"]]).days)
        return got

    for t in range(first + 1, T):
        for j in list(sells):
            if j in pos and (np.isfinite(O[t, j]) or t - pos[j]["seen"] > 10):
                cash += sell(pos.pop(j), 1.0, O[t, j] if np.isfinite(O[t, j]) else C[t, j], t)
                sells.remove(j)
        for j in buys:
            if len(pos) >= bk.NAMES or j in pos or not np.isfinite(O[t, j]):
                continue
            money = min(nav[t - 1] / bk.NAMES, cash)
            if money < 0.2 * nav[t - 1] / bk.NAMES:
                break
            pos[j] = {"sh": money / (O[t, j] * (1 + side)), "px": O[t, j], "t": t, "seen": t}
            cash -= money
        buys = []
        for j in pos:
            if np.isfinite(O[t, j]):
                pos[j]["seen"] = t
        if idx[t].month == 3 and (t + 1 == T or idx[t + 1].month != 3):
            owed = bill.close(idx[t].year)
            if owed > cash:  # sell the same slice of everything
                worth = sum(q["sh"] * C[t, j] * (1 - side) for j, q in pos.items())
                cash += sum(sell(q, (owed - cash) / worth, C[t, j], t) for j, q in list(pos.items()))
            cash -= owed
        nav[t] = cash + sum(q["sh"] * C[t, j] for j, q in pos.items())
        if t in review:
            s = score[review[t]]
            if np.isfinite(s).any():
                sells, buys = bk.decide(s, list(pos), group, blocked=block[review[t]])
    end = cash + sum(sell(q, 1.0, C[-1, j], T - 1) for j, q in pos.items())
    return nav, end - bill.close(idx[-1].year + (idx[-1].month > 3))


def main():
    t0 = time.time()
    x = timing.inputs()
    idx, at, E, waits, group, px = x["idx"], x["at"], x["E"], x["waits"], x["group"], x["px"]
    print(f"inputs {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
    whole, _ = st.book(E, at, px, group, block=waits)
    mine, _ = book(E, at, px, group, idx, waits, st.SIDE)
    print(f"# After tax\n\nWithout tax this book equals the study's to within {np.nanmax(np.abs(mine / whole - 1)):.1e} on every day.\n")
    nifty = {k: v for k, v in st.index_history(idx).items()} or {"Nifty 500": px[3][:, 0]}
    print("| Started, and sold at the end of | Before tax | After tax | Tax and twice the costs | Nifty 500 fund, before | after |\n|---|---|---|---|---|---|")
    out = {}
    for name, (a, z) in SPANS.items():
        s, e = idx.searchsorted(f"{a}-01-01"), idx.searchsorted(f"{z + 1}-01-01")
        k = (at >= s) & (at < e)
        if k.sum() < 50 or not np.isfinite(E[k]).any():
            continue
        cut = lambda bill, side: book(E[k], at[k] - s, tuple(v[s:e] for v in px), group, idx[s:e], waits[k], side, bill)
        first = next(int(t) for i, t in enumerate(at[k] - s) if np.isfinite(E[k][i]).any())
        yearly = lambda v: 100 * (v ** (250 / (e - s - 1 - first)) - 1)
        grown = nifty["Nifty 500"][e - 1] / nifty["Nifty 500"][s + first]
        row = {"before": yearly(cut(None, st.SIDE)[1]), "after": yearly(cut(Bill(), st.SIDE)[1]), "after_twice_the_costs": yearly(cut(Bill(), 2 * st.SIDE)[1]),
               "nifty_500_before": yearly(grown), "nifty_500_after": yearly(grown - LONG * max(grown - 1, 0))}
        out[name] = {k: round(float(v), 1) for k, v in row.items()}
        print(f"| {name} | " + " | ".join(f"{v:.1f}%" for v in out[name].values()) + " |")
    print(f"\nEVIDENCE TAX {json.dumps(out, separators=(',', ':'))}\n\nFinished in {time.time() - t0:.0f}s.")


if __name__ == "__main__":
    main()
