"""From a ranking to a plan: which score, which portfolio rule, and what dips,
results days and the bottom of the list went on to do.

Fixed before any result was seen:
* The scores: a composite of five published "steady strength" signals, one of
  three momentum signals, their average, and linear and tree models fitted to
  the next 21 and 63 sessions (refitted every January on the past only), with
  and without the composite. No delivery data: the live app can't have it for
  every stock.
* A portfolio is looked at once a week and trades at the next open, 0.125% a side.
* Rules are chosen on 2016-2023. 2024-2026 confirms or rejects them.
* The score is chosen on its average over six books (10, 20 or 30 names, sold
  under rank 50 or 70), by the lower of its two t-statistics, against the average
  stock and against the Nifty 500: one lucky setting can't win.
* Dips: a fall of 1.5 standard deviations in 5 sessions beyond the market's,
  or a 2-day RSI under 10. Results: the move beyond the market's on the results
  day and the day after it, known at that close.

What came out: momentum plus steady strength won, and stayed ahead in 2024-2026
(12% a year over the Nifty 500, t 1.5: too short a time to rule out luck).
The fitted models had no edge. (A first run said they did, because blanks in one
input gave away which companies later disappeared; see HINDSIGHT in edge.py.)
Everything after the comparison uses the chosen score, through the same code as
the live app: equity/ranking.py for the score and the labels, book.py for the
weekly review. The app also waits before buying after a heavy fall or badly
received results: each wait alone changed little, so it is there for the reader's
sake, and the app publishes the numbers of the rule with both.
"""
from __future__ import annotations

import json
import os
import sys
import time
import warnings
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from edge import COST, HINDSIGHT, STEP, demo, industries, nw_t, row_corr, show  # noqa: E402

from quantscreener import book as bk  # noqa: E402
from quantscreener.data import nse_equity as ne  # noqa: E402
from quantscreener.equity import factors as fx  # noqa: E402
from quantscreener.equity import ranking as rk  # noqa: E402

warnings.filterwarnings("ignore", message="Mean of empty slice")
PERIODS = {"2016-19": (2016, 2019), "2020-23": (2020, 2023), "2024-26": (2024, 2026)}
SIDE = COST / 2
DEMO = bool(os.environ.get("EDGE_DEMO"))
pct_rank = rk.pct_rank
CHOSEN = "momentum + steady"
BIG_MOVE = rk.BIG_MOVE  # usual sizes: a results move worth acting on
LIVE = "THE APP'S BOOK: the same, no buys in the 10 sessions after a heavy fall or the 60 after bad results"


def load(start: int = 2012):
    if DEMO:
        p, u, ind = demo()
        rng = np.random.default_rng(3)
        days = pd.DataFrame([(C, s) for s in p["close"].columns for C in p["close"].index[rng.integers(0, 60)::62]], columns=["date", "symbol"])
        return p, u, ind, days
    arc = ne.EquityArchive(os.environ.get("HISTORY_DIR", "run/nse_history"))
    arc.update(date(start, 1, 1), workers=8, log_fn=lambda m: print(m, file=sys.stderr))
    p, u = ne.history(arc, date(start, 1, 1), 300)
    days = arc.results_days(date(start, 1, 1))
    rename, _ = ne.companies(arc.isins(date(start, 1, 1)))
    days["symbol"] = [rename.get(s, s) for s in days["symbol"]]
    print(f"{len(days)} results meetings; failures {arc.failures[:5]}", file=sys.stderr)
    return p, u, industries(), days



def walk_forward(F: dict[str, pd.DataFrame], fwd: dict[int, pd.DataFrame], dates, index, inU, hs=(21, 63)) -> dict[str, np.ndarray]:
    """Ranks from 0 to 1 of each model, every year fitted on earlier outcomes."""
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge
    names = [k for k in F if not k.startswith("delivery") and k not in HINDSIGHT]
    X = np.stack([F[k].to_numpy(dtype="float32") for k in names], axis=2)
    out = {}
    for h in hs:
        Y = fwd[h].loc[dates].rank(axis=1, pct=True).to_numpy() - 0.5
        lin, tree = np.full(inU.shape, np.nan), np.full(inU.shape, np.nan)
        for y in range(2016 if not DEMO else 2020, dates[-1].year + 1):
            first = pd.Timestamp(year=y, month=1, day=1)
            known = np.array([index.get_loc(d) + h < index.searchsorted(first) for d in dates])
            tr, te = known[:, None] & inU & np.isfinite(Y), (dates.year == y)[:, None] & inU
            if tr.sum() < 5000 or not te.any():
                continue
            A, B = X[tr], X[te]
            use = [j for j in range(A.shape[1]) if len(np.unique(A[:, j][np.isfinite(A[:, j])][:20000])) > 20]
            A, B = A[:, use], B[:, use]
            lin[te] = Ridge(alpha=2000.0).fit(np.nan_to_num(A), Y[tr]).predict(np.nan_to_num(B))
            tree[te] = HistGradientBoostingRegressor(max_iter=250, learning_rate=0.04, max_leaf_nodes=12, min_samples_leaf=800, l2_regularization=20.0,
                                                     max_features=0.4, random_state=0).fit(A, Y[tr]).predict(B)
        out[f"linear {h}"], out[f"trees {h}"] = pct_rank(lin), pct_rank(tree)
    ok = np.isfinite(out[f"linear {hs[0]}"])
    c = rk.composite({k: F[k].to_numpy() for k in rk.STEADY + rk.MOMENTUM})
    for name, k in (("steady strength", "steady"), ("momentum", "momentum"), (CHOSEN, "rank")):
        out[name] = pct_rank(np.where(ok, c[k], np.nan))
    mix = lambda *ks: pct_rank(np.mean(np.stack([out[k] for k in ks]), axis=0))
    both = {m: [f"{m} {h}" for h in hs] for m in ("linear", "trees")}
    out["linear"], out["trees"] = mix(*both["linear"]), mix(*both["trees"])
    out["steady + linear + trees"] = mix("steady strength", *both["linear"], *both["trees"])
    return out


def noise(like: np.ndarray, seed: int) -> np.ndarray:
    """Ranks without information that drift as slowly as the real ones."""
    x = pd.DataFrame(np.random.default_rng(seed).normal(size=like.shape)).ewm(halflife=8).mean().to_numpy()
    return pct_rank(np.where(np.isfinite(like), x, np.nan))


def book(score, at, px, group, n=bk.NAMES, cap=bk.MAX_PER_INDUSTRY, exit_rank=bk.SELL_UNDER, stop_atr=None, atr=None, block=None, drop=None, buy_at=None):
    """A real portfolio, marked every day. `score` holds ranks at the review
    days `at`. Buys the best at the next open, NAV / n each; sells at the next
    open once the rank is under `exit_rank` (or the stock left the universe),
    or at its stop, or after a day marked in `drop`. book.decide is the live app's.
    `buy_at`: prices to buy at instead of that day's open."""
    O, H, L, C = px
    B = O if buy_at is None else buy_at
    T = len(C)
    review = {int(t): i for i, t in enumerate(at)}
    first = next(int(t) for i, t in enumerate(at) if np.isfinite(score[i]).any())
    nav, cash, pos, sells, buys, trades = np.full(T, np.nan), 1.0, {}, [], [], []
    nav[first] = 1.0
    for t in range(first + 1, T):
        def out(j, price, why):
            nonlocal cash
            q = pos.pop(j)
            cash += q["sh"] * price * (1 - SIDE)
            trades.append((q["t"], t, j, price * (1 - SIDE) / (q["px"] * (1 + SIDE)) - 1, why))
        for j in list(sells):
            if j in pos and (np.isfinite(O[t, j]) or t - pos[j]["seen"] > 10):
                out(j, O[t, j] if np.isfinite(O[t, j]) else C[t, j], "rank")
                sells.remove(j)
        for j in buys:
            if len(pos) >= n or j in pos or not np.isfinite(B[t, j]):
                continue
            money = min(nav[t - 1] / n, cash)
            if money < 0.2 * nav[t - 1] / n:
                break
            pos[j] = {"sh": money / (B[t, j] * (1 + SIDE)), "px": B[t, j], "t": t, "seen": t, "stop": B[t, j] - stop_atr * atr[t - 1, j] if stop_atr else -np.inf}
            cash -= money
        buys = []
        for j in list(pos):
            if np.isfinite(O[t, j]):
                pos[j]["seen"] = t
                if L[t, j] <= pos[j]["stop"]:
                    out(j, min(pos[j]["stop"], O[t, j]), "stop")
        nav[t] = cash + sum(q["sh"] * C[t, j] for j, q in pos.items())
        if t in review:
            s = score[review[t]]
            if not np.isfinite(s).any():
                continue
            sells, buys = bk.decide(s, list(pos), group, n, cap, exit_rank, None if block is None else block[review[t]])
        if drop is not None:
            sells = list(dict.fromkeys([*sells, *(j for j in pos if drop[t, j])]))
    # still held at the end: counted at the last price, or only quick losers would show in the last years
    trades += [(q["t"], T - 1, j, C[-1, j] * (1 - SIDE) / (q["px"] * (1 + SIDE)) - 1, "open") for j, q in pos.items()]
    return nav, trades


def stats(nav: np.ndarray, index, trades=None, bench: np.ndarray | None = None) -> list[dict]:
    rows = []
    r = pd.Series(nav, index=index).dropna().pct_change().dropna()
    b = None if bench is None else pd.Series(bench, index=index).pct_change().reindex(r.index)
    for name, (a, z) in PERIODS.items():
        k = (r.index.year >= a) & (r.index.year <= z)
        x = r[k]
        if len(x) < 120:
            continue
        eq = (1 + x).cumprod()
        row = {"period": name, "a year %": 100 * (eq.iloc[-1] ** (250 / len(x)) - 1), "volatility %": 100 * x.std() * 250 ** .5,
               "return/risk": (x.mean() * 250 - 0.065) / (x.std() * 250 ** .5), "worst fall %": 100 * (eq / eq.cummax() - 1).min()}
        if b is not None:
            q = pd.DataFrame({"a": x, "b": b[k]}).dropna().groupby(pd.Grouper(freq="QE")).apply(lambda d: (1 + d).prod() - 1)
            row["quarters ahead %"] = 100 * (q["a"] > q["b"]).mean()
        if trades is not None:
            t = [(e - s, v) for s, e, _, v, _ in trades if a <= index[s].year <= z]
            v = np.array([v for _, v in t])
            if len(v):
                row |= {"trades a year": len(v) / (len(x) / 250), "days held": np.mean([d for d, _ in t]), "profitable %": 100 * (v > 0).mean(),
                        "avg win %": 100 * v[v > 0].mean(), "avg loss %": 100 * v[v <= 0].mean(), "avg %": 100 * v.mean()}
        rows.append(row)
    return rows


def ahead(nav, bench, index, a: int, z: int) -> tuple[float, float]:
    """Return a year above a benchmark, from monthly differences, and its t-statistic."""
    m = pd.DataFrame({"a": nav, "b": bench}, index=index).dropna().groupby(pd.Grouper(freq="ME")).last().pct_change().dropna()
    d = (m["a"] - m["b"])[(m.index.year >= a) & (m.index.year <= z)]
    return 1200 * d.mean(), d.mean() / d.std() * len(d) ** .5


SPLIT = {"2016-23": (2016, 2023), "2024-26": (2024, 2026)}


def certainty(S, at, px, group, idx, ew, nifty, proof: dict, n_random: int = 300):
    """Does the result survive other settings, and how much is luck?"""
    bench = {"average stock": ew, **({"Nifty 500": nifty["Nifty 500"]} if "Nifty 500" in nifty else {})}
    rows, avg = [], []
    for name in (CHOSEN, "momentum", "steady strength", "linear", "trees", "steady + linear + trees"):
        cells = []
        for n, cap in ((10, 2), (20, 3), (30, 4)):
            for ex in (.5, .7):
                nav, trades = book(S[name], at, px, group, n, cap, ex)
                row = {"score": name, "names": n, "sell under": int(100 * ex)}
                for label, (a, z) in SPLIT.items():
                    for b, v in bench.items():
                        row[f"{label} over {b} %"], row[f"t {label} {b}"] = ahead(nav, v, idx, a, z)
                eq = pd.Series(nav, index=idx).dropna()
                row |= {"worst fall %": 100 * (eq / eq.cummax() - 1).min(), "trades a year": len(trades) / (len(eq) / 250)}
                cells.append(row)
        rows += cells
        c = pd.DataFrame(cells).drop(columns=["score", "names", "sell under"]).mean()
        avg.append({"score": name, **c, "lower t 2016-23": min(c[f"t 2016-23 {b}"] for b in bench)})
    short = lambda d: d.rename(columns=lambda c: c.replace("average stock", "avg").replace("Nifty 500", "N500"))
    show("Every score in every book: return a year above the average stock and the Nifty 500", short(pd.DataFrame(rows)), 1)
    show("Averages over the six books", short(pd.DataFrame(avg).sort_values("lower t 2016-23", ascending=False)), 1, "The first row is the choice the rule makes.")
    luck = []
    for seed in range(n_random):
        nav, _ = book(noise(S[CHOSEN], 100 + seed), at, px, group)
        luck.append({f"{label} over {b} %": ahead(nav, v, idx, a, z)[0] for label, (a, z) in SPLIT.items() for b, v in bench.items()})
    q = pd.DataFrame(luck).quantile([.05, .25, .5, .75, .95, .99])
    show(f"What luck alone does: {n_random} books of 20 random stocks, same rules and costs", short(q.reset_index(names="share of books below")), 2)
    key = {b: b.replace(" ", "_").lower() for b in bench}
    mine = next(r for r in rows if r["score"] == CHOSEN and r["names"] == bk.NAMES and r["sell under"] == round(100 * bk.SELL_UNDER))
    lucky = pd.DataFrame(luck)
    proof["certainty"] = {label: {key[b]: {"ahead_a_year_pct": round(mine[f"{label} over {b} %"], 1), "t": round(mine[f"t {label} {b}"], 1),
                                           "random_books_beaten_pct": round(100 * float((lucky[f"{label} over {b} %"] < mine[f"{label} over {b} %"]).mean()), 1)} for b in bench} for label in SPLIT}


def grouped(name, mask, ex, raw, years, hs, extra=None):
    """Average outcome after a daily condition, one number a day for the t-statistic."""
    rows = []
    for label, (a, z) in PERIODS.items():
        e = mask & ((years >= a) & (years <= z))[:, None]
        if e.sum() < 60:
            continue
        r = {"group": name, "period": label, "cases": int(e.sum())}
        for h in hs:
            x = np.where(e & np.isfinite(ex[h]), ex[h], np.nan)
            d = np.nanmean(x, axis=1)
            r[f"{h}d excess %"], r[f"t{h}"] = 100 * np.nanmean(x), nw_t(d[np.isfinite(d)], max(h // 5, 1))
            y = raw[h][e & np.isfinite(raw[h])]
            r[f"{h}d up %"] = 100 * (y > COST).mean()
        if extra is not None:
            v, dd = extra[0][e & np.isfinite(extra[0])], extra[1][e & np.isfinite(extra[0])]
            r |= {"bounce rule avg %": 100 * v.mean(), "won %": 100 * (v > 0).mean(), "days": dd.mean()}
        rows.append(r)
    return rows


def main():
    t0 = time.time()
    p, u, ind, results = load()
    ever = u.columns[u.notna().any()]
    p, u = {k: v[ever] for k, v in p.items()}, u[ever]
    C, idx = p["close"], p["close"].index
    cl = C.ffill()
    feats = fx.features(p, ind, u)
    print(f"features {time.time() - t0:.0f}s", file=sys.stderr)
    HS = (5, 10, 21, 42, 63)
    fwd = {h: fx.forward_returns(p, h).where(u.notna()) for h in HS}
    dates = C.index[260::STEP]
    at = idx.get_indexer(dates)
    inside, inU = u.notna().to_numpy(), u.loc[dates].notna().to_numpy()
    F = {k: fx.ranks(v.loc[dates], u.loc[dates]) for k, v in feats.items()}
    S = walk_forward(F, fwd, dates, idx, inU)
    print(f"models {time.time() - t0:.0f}s", file=sys.stderr)
    years, dyears = idx.year.to_numpy(), dates.year.to_numpy()
    group = [ind.get(s, s) for s in C.columns]
    big = (u.loc[dates] <= 100).to_numpy()
    E = S[CHOSEN]
    x = fx.surprises(p, -feats["low_beta"], u)
    ear = fx.results_moves(x, results)
    fell = x["fell"].rolling(rk.FELL_SESSIONS, min_periods=1).max().fillna(0).astype(bool).loc[dates].to_numpy()
    bad = (ear <= -BIG_MOVE).to_numpy()
    lately_bad = (ear.ffill(limit=rk.RESULTS_SESSIONS) <= -BIG_MOVE).loc[dates].to_numpy()
    waits = fell | lately_bad  # what the app calls "Wait"
    ew = np.exp(np.log1p(cl.pct_change(fill_method=None).where(u.shift().notna()).clip(-.2, .2).mean(axis=1)).fillna(0).cumsum()).to_numpy()
    nifty = index_history(idx)
    bench = nifty.get("Nifty 500", ew)
    print(f"# From a ranking to a plan\n\n{len(ever)} companies, {idx[0].date()} to {idx[-1].date()}; {len(results)} results meetings, {int(ear.notna().sum().sum())} matched to prices.")
    proof = {"made": idx[-1].date().isoformat(), "version": rk.VERSION, "companies": len(ever), "from": 2016, "to": idx[-1].date().isoformat(), "cost_pct": 100 * COST}

    # ------------------------------------------------------------- 1. which score
    tr = pd.concat([p["high"] - p["low"], (p["high"] - C.shift()).abs(), (p["low"] - C.shift()).abs()]).groupby(level=0).max()
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean().to_numpy()
    px = tuple(a.to_numpy() for a in (p["open"], p["high"], p["low"], cl))
    certainty(S, at, px, group, idx, ew, nifty, proof, 40 if DEMO else 300)
    print(f"scores {time.time() - t0:.0f}s", file=sys.stderr)

    # ------------------------------------------------------------- 2. the book and its variants
    Ebig = pct_rank(np.where(big, E, np.nan))
    sparse = np.full(E.shape, np.nan)
    sparse[::4] = E[::4]
    base = "THE BOOK: 20 names, 3 an industry, sold under rank 70"
    plans = {
        base: dict(score=E),
        "10 names, 2 an industry": dict(score=E, n=10, cap=2),
        "30 names, 4 an industry": dict(score=E, n=30, cap=4),
        "any industry mix": dict(score=E, cap=0),
        "sold under rank 50": dict(score=E, exit_rank=.5),
        "sold under rank 80": dict(score=E, exit_rank=.8),
        "looked at every 4 weeks": dict(score=sparse),
        "with a stop 4 ATR below": dict(score=E, stop_atr=4.0, atr=atr),
        "with a stop 2.5 ATR below": dict(score=E, stop_atr=2.5, atr=atr),
        "no buys within 10 sessions of a heavy fall": dict(score=E, block=fell),
        "no buys within 60 sessions of bad results": dict(score=E, block=lately_bad),
        "the same, and sold after bad results": dict(score=E, block=lately_bad, drop=bad),
        LIVE: dict(score=E, block=waits),
        "100 most traded only, 10 names, 3 an industry": dict(score=Ebig, n=10),
        "steady strength alone": dict(score=S["steady strength"]), "momentum alone": dict(score=S["momentum"]),
        "steady + linear + trees": dict(score=S["steady + linear + trees"]),
        "worst 20: the bottom of the list": dict(score=pct_rank(-E)),
        "20 random stocks": dict(score=noise(E, 1)), "20 other random stocks": dict(score=noise(E, 2)),
    }
    rows, navs, deals = [], {}, {}
    for name, kw in plans.items():
        navs[name], deals[name] = book(at=at, px=px, group=group, **kw)
        rows += [{"plan": name, **r} for r in stats(navs[name], idx, deals[name], bench)]
    global SIDE
    keep, SIDE = SIDE, 2 * SIDE
    nav, trades = book(E, at, px, group)
    SIDE = keep
    rows += [{"plan": "costs twice as high", **r} for r in stats(nav, idx, trades, bench)]
    first = np.isfinite(navs[base])
    for name, b in {"every stock in the universe, equal money, no costs": ew, **nifty}.items():
        rows += [{"plan": name, **r} for r in stats(np.where(first, b, np.nan), idx, None, bench)]
    show("The book on the chosen score, marked every day, after costs", pd.DataFrame(rows), 1,
         "Return/risk = return above 6.5% a year per unit of volatility. Quarters ahead = of the Nifty 500 with dividends.")
    yr = pd.DataFrame({k: pd.Series(np.where(first, v, np.nan), index=idx).dropna().groupby(lambda d: d.year).last() for k, v in
                       {"book": navs[LIVE], "average stock": ew, **nifty}.items()})
    begin = pd.Series({k: np.where(first, v, np.nan)[first][0] for k, v in {"book": navs[LIVE], "average stock": ew, **nifty}.items()})
    yr = 100 * (yr / yr.shift().fillna(begin) - 1)
    show("Year by year, %", yr.reset_index(names="year"), 1, "The book is the one the app runs, with both waits.")
    proof["book"] = {**summary(navs[LIVE], idx, deals[LIVE]), "rule": {"names": bk.NAMES, "per_industry": bk.MAX_PER_INDUSTRY, "sell_under": round(100 * bk.SELL_UNDER)},
                     "others": {k: summary(np.where(first, v, np.nan), idx) for k, v in {"average stock": ew, **nifty}.items()},
                     "years": [{"year": int(y), **{k: round(float(v), 1) for k, v in r.items()}} for y, r in yr.iterrows()]}
    few = {"a year %": "a_year_pct", "worst fall %": "worst_fall_pct", "quarters ahead %": "quarters_ahead_pct", "profitable %": "profitable_pct"}
    by_period = lambda nav, trades=None: {r["period"]: {few[k]: round(float(v), 1) for k, v in r.items() if k in few and np.isfinite(v)} for r in stats(nav, idx, trades, bench)}
    proof["book"]["periods"] = {"book": by_period(navs[LIVE], deals[LIVE]), "without the waits": by_period(navs[base], deals[base]), **{k: by_period(np.where(first, v, np.nan)) for k, v in {"average stock": ew, **nifty}.items()}}
    month = pd.DataFrame({k: pd.Series(np.where(first, v, np.nan), index=idx).dropna().resample("ME").last() for k, v in {"book": navs[LIVE], "average stock": ew, **nifty}.items()})
    proof["book"]["curve"] = {"dates": [min(d, idx[-1]).date().isoformat() for d in month.index], **{k: [round(100 * float(x), 1) for x in month[k] / begin[k]] for k in month}}
    big_plan = "100 most traded only, 10 names, 3 an industry"
    proof["book"]["largest_only"] = by_period(navs[big_plan], deals[big_plan])
    print(f"book {time.time() - t0:.0f}s", file=sys.stderr)

    # ------------------------------------------------------------- 3. what a score has meant
    ex = {h: fwd[h].sub(fwd[h].mean(axis=1), axis=0).loc[dates].to_numpy() for h in HS}
    raw = {h: fwd[h].loc[dates].to_numpy() for h in HS}
    vol = -feats["low_vol"].loc[dates].to_numpy()
    bands = {"90-100": (.9, 1.01), "70-90": (.7, .9), "30-70": (.3, .7), "10-30": (.1, .3), "0-10": (0, .1)}
    rows = []
    proof["labels"], proof["largest"] = {}, {}
    # a label is a place among all 300, also for a giant: "largest" is what it meant for the 100 most traded
    into = {"all 300": "labels", "100 most traded, by the same labels": "largest"}
    for scope, member, sc in (("all 300", inU, E), ("100 most traded, by the same labels", big, E), ("100 most traded, ranked among themselves", big, Ebig)):
        for h in (10, 21, 63):
            groups = {b: (sc > lo) & (sc <= hi) for b, (lo, hi) in bands.items()}
            on = sc > rk.BUY
            before = np.stack([np.vstack([np.zeros((w, sc.shape[1]), bool), on[:-w]]) for w in range(1, 9)])
            groups |= {"on the buy list, not in the 4 weeks before": on & ~waits & ~before[:4].any(0), "on the buy list for 8 weeks or more": on & ~waits & before.all(0)}
            groups |= {"Buy list": (sc > rk.BUY) & ~waits, "Wait": (sc > rk.BUY) & waits, "Hold": (sc > rk.KEEP) & (sc <= rk.BUY),
                       "Neutral": (sc > rk.WEAK) & (sc <= rk.KEEP), "Avoid": sc <= rk.WEAK}
            for b, inside_ in groups.items():
                k0 = member & inside_ & np.isfinite(raw[h])
                for label, (a, z) in {**PERIODS, "2016-26": (2016, 2026)}.items():
                    k = k0 & ((dyears >= a) & (dyears <= z))[:, None]
                    if k.sum() < 200:
                        continue
                    r = outcome(raw[h], ex[h], k, h, vol)
                    rows.append({"stocks": scope, "hold": h, "score": b, "period": label, **{n: v for n, v in r.items() if n != "z"}})
                    if scope in into and b in ("Buy list", "Wait", "Hold", "Neutral", "Avoid"):
                        at_ = proof[into[scope]].setdefault(str(h), {}).setdefault(b, {})
                        at_["all" if label == "2016-26" else label] = {n: (v if n == "z" else round(v, 2)) for n, v in r.items() if scope == "all 300" or n != "z"}
    show("What each part of the list went on to do", pd.DataFrame(rows), 1, "Chosen score, out of sample. Excess = minus the average stock, before costs. t from weekly averages.")

    # ------------------------------------------------------------- 4. how many stocks
    rng, rows, n500 = np.random.default_rng(0), [], nifty.get("Nifty 500", ew)
    wk = [i for i in range(len(dates)) if np.isfinite(E[i]).sum() > 100 and at[i] + 64 < len(idx)]
    for n in (1, 2, 3, 5, 10, 15):
        got, beat = [], []
        for i in wk:
            top = np.flatnonzero((E[i] > rk.BUY) & ~waits[i] & np.isfinite(raw[63][i]))
            if len(top) < 15:
                continue
            b = n500[at[i] + 63] / n500[at[i]] - 1
            for _ in range(8):
                g = raw[63][i][rng.choice(top, n, replace=False)].mean() - COST
                got.append(g), beat.append(g > b)
        g = np.array(got)
        rows.append({"stocks held": n, "made money %": 100 * (g > 0).mean(), "beat the Nifty 500 %": 100 * np.mean(beat), "average %": 100 * g.mean(),
                     "worst tenth: at best %": 100 * np.quantile(g, .1), "worst hundredth: at best %": 100 * np.quantile(g, .01), "lost over 10% in": 100 * (g < -.1).mean()})
    show("Holding only a few of the buy list, for 63 sessions", pd.DataFrame(rows), 1)
    proof["how_many"] = [{k: round(float(v), 1) for k, v in r.items()} for r in rows]

    # ------------------------------------------------------------- 5. dips
    Ed = pd.DataFrame(E, index=dates, columns=C.columns).reindex(idx).ffill(limit=STEP).to_numpy()
    z5 = (x["resid"].rolling(5).sum() / (x["rvol"].shift(5) * 5 ** .5)).to_numpy()
    rsi2 = fx.rsi(cl).to_numpy()
    above = (cl > cl.rolling(200).mean()).to_numpy() & inside
    exd, rawd = {h: fwd[h].sub(fwd[h].mean(axis=1), axis=0).to_numpy() for h in HS}, {h: fwd[h].to_numpy() for h in HS}
    # the bounce rule: buy the next open, sell at the first close above the 10-day average, after 10 sessions at the latest
    Oa, Ca, sma10 = px[0], px[3], cl.rolling(10).mean().to_numpy()
    T = len(idx)
    ret, held, open_ = np.full(Ca.shape, np.nan), np.full(Ca.shape, np.nan), np.isfinite(np.roll(Oa, -1, 0))
    for d in range(1, 11):
        c = np.full(Ca.shape, np.nan)
        c[:T - d] = Ca[d:]
        over = np.zeros(Ca.shape, bool)
        over[:T - d] = Ca[d:] > sma10[d:]
        k = np.isnan(ret) & open_ & np.isfinite(c) & (over | (d == 10))
        ret[k], held[k] = (c / np.roll(Oa, -1, 0) - 1 - COST)[k], d
    scored = np.isfinite(Ed)
    cond = {"top tenth, any day": Ed > .9, "top tenth, RSI(2) under 10": (Ed > .9) & (rsi2 < 10), "top fifth, any day": Ed > .8, "top fifth, RSI(2) under 10": (Ed > .8) & (rsi2 < 10),
            "top fifth after a 1.5+ sigma fall in 5 sessions": (Ed > .8) & (z5 <= -1.5), "above its 200-day line, RSI(2) under 10": above & (rsi2 < 10) & scored,
            "any stock after a 1.5+ sigma fall": inside & (z5 <= -1.5) & scored, "bottom fifth after a 1.5+ sigma fall": (Ed <= .2) & (z5 <= -1.5), "any stock, any day": inside & scored}
    rows = []
    for name, k in cond.items():
        rows += grouped(name, k & inside, exd, rawd, years, (5, 10, 21), (ret, held))
    show("Buying after a dip", pd.DataFrame(rows), 2, "Bounce rule: buy at the next open, sell at the first close above the 10-day average, after 10 sessions at the latest; net of costs.")
    v = ret[(Ed > .8) & (rsi2 < 10) & inside & np.isfinite(ret) & (years >= 2016)[:, None]]
    proof["dips"] = {"trades": len(v), "won_pct": round(100 * float((v > 0).mean()), 1), "avg_net_pct": round(100 * float(v.mean()), 2),
                     "avg_win_pct": round(100 * float(v[v > 0].mean()), 1), "avg_loss_pct": round(100 * float(v[v <= 0].mean()), 1),
                     "by_period": {r["period"]: round(r["bounce rule avg %"], 2) for r in rows if r["group"] == "top fifth, RSI(2) under 10"}}
    # a limit order under the market against buying at the open
    rows = []
    order = np.argsort(-np.where(np.isfinite(E), E, -1), axis=1)[:, :20]
    ok = np.isfinite(E).any(1)
    tt, jj = np.repeat(at[ok], 20), order[ok].ravel()
    keep = tt + 64 < T
    tt, jj = tt[keep], jj[keep]
    for h in (21, 63):
        end = Ca[tt + h, jj]
        for k_atr in (None, .5, 1.0, 2.0):
            if k_atr is None:
                fill, price = np.ones(len(tt), bool), Oa[tt + 1, jj]
            else:
                lim = Ca[tt, jj] - k_atr * atr[tt, jj]
                fill, price = np.zeros(len(tt), bool), np.full(len(tt), np.nan)
                for d in range(1, 6):
                    hit = ~fill & (px[2][tt + d, jj] <= lim)
                    price[hit] = np.minimum(lim, Oa[tt + d, jj])[hit]
                    fill |= hit
            r = np.where(fill, end / price - 1 - COST, 0.0)
            nxt = end / Oa[tt + 1, jj] - 1 - COST
            for label, (a, z) in {**PERIODS, "2016-26": (2016, 2026)}.items():
                w = (years[tt] >= a) & (years[tt] <= z) & np.isfinite(nxt) & np.isfinite(r)
                rows.append({"sell after": h, "order": "next open" if k_atr is None else f"limit {k_atr} ATR under the close, 5 sessions", "period": label, "signals": int(w.sum()),
                             "filled %": 100 * fill[w].mean(), "avg % of the filled": 100 * r[w & fill].mean(), "avg % a signal": 100 * r[w].mean(),
                             "what the missed ones made %": 100 * nxt[w & ~fill].mean() if (w & ~fill).any() else np.nan})
    show("Waiting for a lower price, top 20", pd.DataFrame(rows), 2)
    q = {(r["sell after"], r["order"]): r for r in rows if r["period"] == "2016-26"}
    lim = q[21, "limit 1.0 ATR under the close, 5 sessions"]
    proof["waiting"] = {"open_avg_pct": round(q[21, "next open"]["avg % a signal"], 2), "limit_avg_pct": round(lim["avg % a signal"], 2),
                        "filled_pct": round(lim["filled %"]), "missed_avg_pct": round(lim["what the missed ones made %"], 2)}
    print(f"dips {time.time() - t0:.0f}s", file=sys.stderr)

    # ------------------------------------------------------------- 6. results days
    k0, move = ear.notna().to_numpy() & inside, ear.to_numpy()
    good = {"any stock with results": k0, "move over 1.5": k0 & (move >= 1.5), "over 1.5, top half": k0 & (move >= 1.5) & (Ed > .5), "over 1.5, top 30%": k0 & (move >= 1.5) & (Ed > .7),
            "over 1.5, bottom half": k0 & (move >= 1.5) & (Ed <= .5), "over 3, top half": k0 & (move >= 3) & (Ed > .5), "-1.5 to 1.5": k0 & (np.abs(move) < 1.5),
            "under -1.5": k0 & (move <= -1.5), "under -1.5, top half": k0 & (move <= -1.5) & (Ed > .5), "under -3": k0 & (move <= -3)}
    month, rows = pd.PeriodIndex(idx, freq="M").asi8, []
    vday = -feats["low_vol"].to_numpy()
    proof["results"] = {}
    for name, k in good.items():
        for h in (10, 21, 42, 63):
            for label, (a, z) in {**PERIODS, "2016-26": (2016, 2026)}.items():
                w = k & ((years >= a) & (years <= z))[:, None] & np.isfinite(rawd[h])
                if w.sum() < 60:
                    continue
                by = pd.Series(exd[h][w]).groupby(month[np.nonzero(w)[0]]).mean()  # one number a month: a season's trades are not independent
                r = outcome(rawd[h], exd[h], w, h, vday)
                r["t"] = by.mean() / by.std() * len(by) ** .5
                rows.append({"trade": name, "hold": h, "period": label, **{n: v for n, v in r.items() if n != "z"}})
                if name in ("over 1.5, top half", "under -1.5") and h in (21, 63):
                    at_ = proof["results"].setdefault("up" if name[0] == "o" else "down", {}).setdefault(str(h), {})
                    at_["all" if label == "2016-26" else label] = {n: (v if n == "z" else round(v, 2)) for n, v in r.items()}
    show("Results trades: bought at the open two sessions after the results", pd.DataFrame(rows), 1, "t from monthly averages.")
    pre, big_day = x["resid"].rolling(10).sum().shift(), pd.concat([x["resid"].abs(), x["resid"].shift(-1).abs()]).groupby(level=0).max() / x["rvol"].shift()
    day0 = ear.shift(-1).notna().to_numpy() & inside
    rows = []
    for label, (a, z) in PERIODS.items():
        w = day0 & ((years >= a) & (years <= z))[:, None]
        g, b = pre.to_numpy()[w], big_day.to_numpy()[w]
        g, b = g[np.isfinite(g)], b[np.isfinite(b)]
        if len(g):
            rows.append({"period": label, "results days": len(g), "excess over the 10 sessions before %": 100 * g.mean(), "up before %": 100 * (g > 0).mean(),
                         "typical results move, sigmas": np.median(b), "over 3 sigma %": 100 * (b > 3).mean()})
    show("Around the results day", pd.DataFrame(rows), 2)

    # ------------------------------------------------------------- 7. the US list
    if not DEMO:
        try:
            proof["us"] = us_table()
        except Exception as e:
            print(f"\nUS test failed: {e}")
        overlap(u)
    print(f"\nEVIDENCE {json.dumps(proof, separators=(',', ':'), default=float)}\n\nFinished in {time.time() - t0:.0f}s.")


def index_history(idx) -> dict[str, np.ndarray]:
    """Nifty 50 and 500 with about 1.3% a year of dividends added."""
    out = {}
    if DEMO:
        return out
    try:
        import yfinance as yf
        for name, sym in {"Nifty 50": "^NSEI", "Nifty 500": "^CRSLDX"}.items():
            y = yf.Ticker(sym).history(start="2012-01-01", interval="1d")["Close"].dropna()
            y.index = y.index.tz_localize(None).normalize()
            y = y[~y.index.duplicated()].reindex(idx).ffill().bfill()
            out[name] = (y * np.exp(0.013 / 250 * np.arange(len(y)))).to_numpy()
    except Exception as e:
        print("index history:", e, file=sys.stderr)
    return out


def outcome(raw, excess, k, h, vol) -> dict:
    """What a set of trades (True in `k`) made, bought at the next open and held h sessions."""
    v, e = raw[k] - COST, np.where(k & np.isfinite(excess), excess, np.nan)
    d = np.nanmean(e, axis=1)
    d = d[np.isfinite(d)]
    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.log1p(raw[k]) / (vol[k] * h ** .5)
    z = z[np.isfinite(z)]
    return {"trades": int(k.sum()), "profitable %": 100 * (v > 0).mean(), "avg net %": 100 * v.mean(), "median %": 100 * np.median(v),
            "worst tenth %": 100 * np.quantile(v, .1), "best tenth %": 100 * np.quantile(v, .9), "beat average stock %": 100 * (excess[k] > 0).mean(),
            "excess %": 100 * np.nanmean(e), "t": nw_t(d, max(h // STEP - 1, 0)), "z": [round(float(np.quantile(z, q)), 3) for q in (.05, .1, .25, .5, .75, .9, .95)]}


def summary(nav, idx, trades=None) -> dict:
    """The whole test in a few numbers."""
    eq = pd.Series(nav, index=idx).dropna()
    r = eq.pct_change().dropna()
    out = {"a_year_pct": 100 * ((eq.iloc[-1] / eq.iloc[0]) ** (250 / len(r)) - 1), "volatility_pct": 100 * r.std() * 250 ** .5, "worst_fall_pct": 100 * (eq / eq.cummax() - 1).min()}
    if trades:
        v, held = np.array([t[3] for t in trades]), np.array([t[1] - t[0] for t in trades])
        out |= {"trades": len(v), "trades_a_year": len(v) / (len(r) / 250), "sessions_held": float(np.median(held)), "profitable_pct": 100 * (v > 0).mean(),
                "avg_win_pct": 100 * v[v > 0].mean(), "avg_loss_pct": 100 * v[v <= 0].mean(), "avg_pct": 100 * v.mean()}
    return {k: round(float(v), 1) for k, v in out.items()}


def overlap(u: pd.DataFrame):
    """How much of the app's list the tested universe covers today."""
    from quantscreener.data import nse_indices as ni
    mine = {r["symbol"] for k in ("nifty100", "midcap100", "smallcap100") for r in ni.constituents(k, None)[0]}
    now = set(u.columns[u.iloc[-1].notna()])
    print(f"\nThe app follows {len(mine)} index members; {len(mine & now)} of them are among today's 300 most traded.")


def us_table():
    """The same score on today's 86 US large caps. The list was drawn up today,
    so past winners are over-represented."""
    import yfinance as yf

    from quantscreener.universe import US_LARGE_CAP
    d = yf.download(list(US_LARGE_CAP), start="2012-01-01", auto_adjust=True, progress=False, threads=True)
    p = {k.lower(): d[k] for k in ("Open", "High", "Low", "Close", "Volume")}
    p["value"] = p["close"] * p["volume"]
    f = fx.features(p)
    dates = p["close"].index[260::STEP]
    y = dates.year.to_numpy()
    R = {k: fx.ranks(v.loc[dates]).to_numpy() for k, v in f.items()}
    c = rk.composite({k: R[k] for k in rk.STEADY + rk.MOMENTUM})
    sets = {CHOSEN: c["rank"], "steady strength": c["steady"], "momentum": c["momentum"],
            "low volatility": R["low_vol"], "52-week high": R["high_52w"], "reversal": R["rev_5"]}
    rows = []
    for name, x in sets.items():
        x = pct_rank(x)
        for h in (21, 63):
            fw = fx.forward_returns(p, h).loc[dates]
            ic = row_corr(x, fw.rank(axis=1, pct=True).to_numpy())
            e = np.nanmean(np.where(x > .88, fw.sub(fw.mean(axis=1), axis=0), np.nan), axis=1)
            for label, (a, z) in {"2013-19": (2013, 2019), "2020-26": (2020, 2026)}.items():
                w = (y >= a) & (y <= z)
                rows.append({"signal": name, "hold": h, "period": label, "IC": 100 * np.nanmean(ic[w]), "t": nw_t(ic[w], h // STEP),
                             "top 10 excess %": 100 * np.nanmean(e[w]), "t of excess": nw_t(e[w], h // STEP)})
    show("The same signals on our US list", pd.DataFrame(rows), 1, f"{p['close'].shape[1]} stocks, today's list, so survivors only.")
    return {"stocks": p["close"].shape[1], **{f"{r['hold']}/{r['period']}": {"top_10_excess_pct": round(r["top 10 excess %"], 2), "t": round(r["t of excess"], 1)}
                                              for r in rows if r["signal"] == CHOSEN}}


if __name__ == "__main__":
    main()
