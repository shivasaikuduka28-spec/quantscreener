"""From a ranking to a plan: a model portfolio, buying dips, results days and
what to avoid.

Fixed before any result was seen:
* The score is the average rank of five models: a composite of five published
  signals (no fitting) and a linear and a tree model fitted to the next 21 and
  63 sessions, refitted every January on the past only. None is picked for its
  result; single models are shown for comparison only. Delivery data is left
  out, because the live app can't have it for every stock.
* The book is checked once a week and trades at the next open, 0.125% a side.
* Rules are chosen on 2016-2023. 2024-2026 confirms or rejects them.
* The score is chosen on its average over six books (10, 20 or 30 names, sold
  under rank 50 or 70), by the lower of its two t-statistics, against the average
  stock and against the Nifty 500: one lucky setting can't win.
* Dips: a fall of 1.5 standard deviations in 5 sessions beyond the market's,
  or a 2-day RSI under 10. Results: the move beyond the market's on the results
  day and the day after it, known at that close.
"""
from __future__ import annotations

import os
import sys
import time
import warnings
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from edge import CLASSIC, COST, HINDSIGHT, STEP, demo, industries, nw_t, row_corr, show  # noqa: E402

from quantscreener.data import nse_equity as ne  # noqa: E402
from quantscreener.equity import factors as fx  # noqa: E402

warnings.filterwarnings("ignore", message="Mean of empty slice")
PERIODS = {"2016-19": (2016, 2019), "2020-23": (2020, 2023), "2024-26": (2024, 2026)}
SIDE = COST / 2
DEMO = bool(os.environ.get("EDGE_DEMO"))
pct_rank = lambda a: pd.DataFrame(a).rank(axis=1, pct=True).to_numpy()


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


MOMENTUM = ("mom_12_1", "mom_6_1", "trend_200")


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
    out["classic"] = pct_rank(np.where(ok, np.nanmean(np.stack([F[k].to_numpy() for k in CLASSIC]), axis=0), np.nan))
    out["momentum"] = pct_rank(np.where(ok, np.nanmean(np.stack([F[k].to_numpy() for k in MOMENTUM]), axis=0), np.nan))
    mix = lambda *ks: pct_rank(np.mean(np.stack([out[k] for k in ks]), axis=0))
    both = {m: [f"{m} {h}" for h in hs] for m in ("linear", "trees")}
    out["ensemble"] = mix("classic", *both["linear"], *both["trees"])
    out["linear"], out["trees"], out["classic + momentum"] = mix(*both["linear"]), mix(*both["trees"]), mix("classic", "momentum")
    return out


def noise(like: np.ndarray, seed: int) -> np.ndarray:
    """Ranks without information that drift as slowly as the real ones."""
    x = pd.DataFrame(np.random.default_rng(seed).normal(size=like.shape)).ewm(halflife=8).mean().to_numpy()
    return pct_rank(np.where(np.isfinite(like), x, np.nan))


def book(score, at, px, group, n, cap, exit_rank, stop_atr=None, atr=None, block=None, rank_in=None):
    """A real portfolio, marked every day. `score` holds ranks at the review
    days `at`. Buys the best at the next open, NAV / n each; sells at the next
    open once the rank is under `exit_rank` (or the stock left the universe),
    or at its stop."""
    O, H, L, C = px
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
            if len(pos) >= n or j in pos or not np.isfinite(O[t, j]):
                continue
            money = min(nav[t - 1] / n, cash)
            if money < 0.2 * nav[t - 1] / n:
                break
            pos[j] = {"sh": money / (O[t, j] * (1 + SIDE)), "px": O[t, j], "t": t, "seen": t, "stop": O[t, j] - stop_atr * atr[t - 1, j] if stop_atr else -np.inf}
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
            sells = [j for j in pos if not s[j] >= exit_rank]
            keep = [j for j in pos if j not in sells]
            used = {}
            for j in keep:
                used[group[j]] = used.get(group[j], 0) + 1
            free = n - len(keep)
            for j in np.argsort(-np.where(np.isfinite(s), s, -1)):
                if free <= 0 or not s[j] > max(exit_rank, 0.5):
                    break
                if j in keep or (block is not None and block[review[t], j]) or (cap and used.get(group[j], 0) >= cap):
                    continue
                buys.append(int(j))
                used[group[j]] = used.get(group[j], 0) + 1
                free -= 1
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


def certainty(S, at, px, group, idx, ew, nifty, n_random: int = 300):
    """Does the result survive other settings, and how much is luck?"""
    bench = {"average stock": ew, **({"Nifty 500": nifty["Nifty 500"]} if "Nifty 500" in nifty else {})}
    rows, avg = [], []
    for name in ("ensemble", "classic", "momentum", "classic + momentum", "linear", "trees"):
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
        nav, _ = book(noise(S["ensemble"], 100 + seed), at, px, group, 20, 3, .7)
        luck.append({f"{label} over {b} %": ahead(nav, v, idx, a, z)[0] for label, (a, z) in SPLIT.items() for b, v in bench.items()})
    q = pd.DataFrame(luck).quantile([.05, .25, .5, .75, .95, .99])
    show(f"What luck alone does: {n_random} books of 20 random stocks, same rules and costs", short(q.reset_index(names="share of books below")), 2)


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
    HS = (5, 10, 21, 63)
    fwd = {h: fx.forward_returns(p, h).where(u.notna()) for h in HS}
    dates = C.index[260::STEP]
    at = idx.get_indexer(dates)
    inU = u.loc[dates].notna().to_numpy()
    F = {k: fx.ranks(v.loc[dates], u.loc[dates]) for k, v in feats.items()}
    S = walk_forward(F, fwd, dates, idx, inU)
    print(f"models {time.time() - t0:.0f}s", file=sys.stderr)
    years = idx.year.to_numpy()
    group = [ind.get(s, s) for s in C.columns]
    big = (u.loc[dates] <= 100).to_numpy()
    print(f"# From a ranking to a plan\n\n{len(ever)} companies, {idx[0].date()} to {idx[-1].date()}; {len(results)} results meetings.")

    # ------------------------------------------------------------- 1. the book
    lr = np.log(cl).diff()
    m = lr.where(u.shift().notna()).clip(-.2, .2).mean(axis=1)
    ew = np.exp(np.log1p(cl.pct_change(fill_method=None).where(u.shift().notna()).clip(-.2, .2).mean(axis=1)).fillna(0).cumsum()).to_numpy()
    nifty = {}
    if not DEMO:
        try:
            import yfinance as yf
            for name, sym in {"Nifty 50": "^NSEI", "Nifty 500": "^CRSLDX"}.items():
                y = yf.Ticker(sym).history(start="2012-01-01", interval="1d")["Close"].dropna()
                y.index = y.index.tz_localize(None).normalize()
                y = y[~y.index.duplicated()].reindex(idx).ffill().bfill()
                nifty[name] = (y * np.exp(0.013 / 250 * np.arange(len(y)))).to_numpy()  # with about 1.3% a year of dividends
        except Exception as e:
            print("index history:", e, file=sys.stderr)
    bench = nifty.get("Nifty 50", ew)
    tr = pd.concat([p["high"] - p["low"], (p["high"] - C.shift()).abs(), (p["low"] - C.shift()).abs()]).groupby(level=0).max()
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    beta = -feats["low_beta"]
    resid = lr - beta.shift().mul(m, axis=0)
    v60 = lr.rolling(60, min_periods=48).std()
    rv = resid.rolling(60, min_periods=48).std()
    heavy = p["value"] / p["value"].rolling(60, min_periods=40).median().shift()
    fell = ((resid / rv.shift()) <= -3) & (heavy >= 2)
    recent_fall = fell.rolling(10, min_periods=1).max().fillna(0).astype(bool).loc[dates].to_numpy()
    px = tuple(a.to_numpy() for a in (p["open"], p["high"], p["low"], cl))
    a_ = atr.to_numpy()
    E = S["ensemble"]
    Ebig = pct_rank(np.where(big, E, np.nan))
    plans = {
        "A. 10 names, 2 an industry, sell under rank 50": dict(score=E, n=10, cap=2, exit_rank=.5),
        "B. 20 names, 3 an industry, sell under rank 50": dict(score=E, n=20, cap=3, exit_rank=.5),
        "C. as B, sell under rank 70": dict(score=E, n=20, cap=3, exit_rank=.7),
        "D. as B, sell under rank 30": dict(score=E, n=20, cap=3, exit_rank=.3),
        "E. as B, with a stop 4 ATR below": dict(score=E, n=20, cap=3, exit_rank=.5, stop_atr=4.0, atr=a_),
        "F. as B, no buys within 10 sessions of a heavy fall": dict(score=E, n=20, cap=3, exit_rank=.5, block=recent_fall),
        "G. as B, any industry mix": dict(score=E, n=20, cap=0, exit_rank=.5),
        "H. 100 most traded only: 10 names, 3 an industry, rank 50": dict(score=Ebig, n=10, cap=3, exit_rank=.5),
        **{f"B with the {k} model alone": dict(score=S[k], n=20, cap=3, exit_rank=.5) for k in ("classic", "linear 21", "linear 63", "trees 21", "trees 63", "momentum")},
        "worst 20: the bottom of the list, for comparison": dict(score=pct_rank(-E), n=20, cap=3, exit_rank=.5),
        "20 random stocks, same rule, for comparison": dict(score=noise(E, 1), n=20, cap=3, exit_rank=.5),
        "20 other random stocks": dict(score=noise(E, 2), n=20, cap=3, exit_rank=.5),
    }
    rows, navs = [], {}
    for name, kw in plans.items():
        nav, trades = book(at=at, px=px, group=group, **kw)
        navs[name] = nav
        rows += [{"plan": name, **r} for r in stats(nav, idx, trades, bench)]
    first = np.isfinite(navs[next(iter(plans))])
    for name, b in {"every stock in the universe, equal money, no costs": ew, **nifty}.items():
        rows += [{"plan": name, **r} for r in stats(np.where(first, b, np.nan), idx, None, bench)]
    show("A portfolio run on the ranking, marked every day, after costs", pd.DataFrame(rows), 1,
         "Return/risk = return above 6.5% a year per unit of volatility. Quarters ahead = of the Nifty 50 with dividends.")
    yr = pd.DataFrame({k: pd.Series(np.where(first, v, np.nan), index=idx).dropna().groupby(lambda d: d.year).last() for k, v in
                       {**{k[:1]: navs[k] for k in plans if k[1] == "."}, "universe": ew, **nifty}.items()})
    yr = 100 * (yr / yr.shift().fillna(pd.Series({c: 1.0 if len(c) == 1 else np.nan for c in yr})) - 1)
    show("Year by year, %", yr.reset_index(names="year"), 1)
    certainty(S, at, px, group, idx, ew, nifty, 40 if DEMO else 300)
    # the chosen rule under other habits: fewer reviews, higher costs
    rows = []
    for every in (1, 2, 4, 13):
        for start in sorted({0, every // 2}):
            sc = np.full(E.shape, np.nan)
            sc[start::every] = E[start::every]
            nav, trades = book(sc, at, px, group, 20, 3, .7)
            rows += [{"book": f"looked at every {every} week(s), starting in week {start}", **r} for r in stats(nav, idx, trades, bench)]
    global SIDE
    keep, SIDE = SIDE, 0.0025
    nav, trades = book(E, at, px, group, 20, 3, .7)
    SIDE = keep
    rows += [{"book": "weekly, costs twice as high", **r} for r in stats(nav, idx, trades, bench)]
    show("Ensemble, 20 names, sold under rank 70, with other habits", pd.DataFrame(rows), 1)
    print(f"book {time.time() - t0:.0f}s", file=sys.stderr)

    # ------------------------------------------------------------- 2. what a score has meant
    dyears = dates.year.to_numpy()
    ex = {h: fwd[h].sub(fwd[h].mean(axis=1), axis=0).loc[dates].to_numpy() for h in HS}
    raw = {h: fwd[h].loc[dates].to_numpy() for h in HS}
    vol = v60.loc[dates].to_numpy()
    rows, zrows = [], []
    buckets = {"90-100": (.9, 1.01), "80-90": (.8, .9), "50-80": (.5, .8), "20-50": (.2, .5), "10-20": (.1, .2), "0-10": (0, .1)}
    for scope, inside, sc in (("all 300", inU, E), ("100 most traded", big, Ebig)):
        for h in (10, 21, 63):
            for b, (lo, hi) in buckets.items():
                for label, (a, z) in PERIODS.items():
                    k = inside & (sc > lo) & (sc <= hi) & ((dyears >= a) & (dyears <= z))[:, None] & np.isfinite(raw[h])
                    if k.sum() < 200:
                        continue
                    x, e = raw[h][k] - COST, np.where(k, ex[h], np.nan)
                    d = np.nanmean(e, axis=1)
                    rows.append({"stocks": scope, "hold": h, "score": b, "period": label, "cases": int(k.sum()), "profitable %": 100 * (x > 0).mean(), "avg net %": 100 * x.mean(),
                                 "worst tenth %": 100 * np.quantile(x, .1), "median %": 100 * np.median(x), "best tenth %": 100 * np.quantile(x, .9),
                                 "beat average stock %": 100 * (ex[h][k] > 0).mean(), "excess %": 100 * np.nanmean(e), "t": nw_t(d[np.isfinite(d)], max(h // STEP - 1, 0)),
                                 "weeks behind %": 100 * (d[np.isfinite(d)] < 0).mean()})
                    if scope == "all 300":
                        zz = np.log1p(raw[h][k]) / (vol[k] * h ** .5)
                        zz = zz[np.isfinite(zz)]
                        zrows.append({"hold": h, "score": b, "period": label, **{f"q{q}": np.quantile(zz, q / 100) for q in (5, 10, 25, 50, 75, 90, 95)}, "std": zz.std()})
    show("What each part of the list went on to do", pd.DataFrame(rows), 1, "Ensemble score, out of sample. Excess = minus the average stock, before costs.")
    show("The same outcomes in units of each stock's own volatility", pd.DataFrame(zrows), 2, "log return / (60-day volatility x root of the sessions held). A normal curve would give -1.64, -1.28, -0.67, 0, 0.67, 1.28, 1.64.")

    # ------------------------------------------------------------- 3. dips
    Ed = pd.DataFrame(E, index=dates, columns=C.columns).reindex(idx).ffill(limit=STEP).to_numpy()
    z5 = (resid.rolling(5).sum() / (rv.shift(5) * 5 ** .5)).to_numpy()
    dlt = cl.diff()
    up, dn = dlt.clip(lower=0).ewm(alpha=.5, adjust=False).mean(), (-dlt.clip(upper=0)).ewm(alpha=.5, adjust=False).mean()
    rsi2 = (100 * up / (up + dn).replace(0, np.nan)).to_numpy()
    above = (cl > cl.rolling(200).mean()).to_numpy() & u.notna().to_numpy()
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
    inside = u.notna().to_numpy()
    scored = np.isfinite(Ed)
    cond = {"top fifth, any day": Ed > .8, "top fifth after a 1.5+ sigma fall in 5 sessions": (Ed > .8) & (z5 <= -1.5), "top fifth, RSI(2) under 10": (Ed > .8) & (rsi2 < 10),
            "above its 200-day line, RSI(2) under 10": above & (rsi2 < 10) & scored, "above its 200-day line, 1.5+ sigma fall": above & (z5 <= -1.5) & scored,
            "any stock after a 1.5+ sigma fall": inside & (z5 <= -1.5) & scored, "bottom fifth after a 1.5+ sigma fall": (Ed <= .2) & (z5 <= -1.5), "any stock, any day": inside & scored}
    rows = []
    for name, k in cond.items():
        rows += grouped(name, k & inside, exd, rawd, years, (5, 10, 21), (ret, held))
    show("Buying after a dip", pd.DataFrame(rows), 2, "Bounce rule: buy at the next open, sell at the first close above the 10-day average, after 10 sessions at the latest; net of costs.")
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
                fill = np.ones(len(tt), bool)
                price = Oa[tt + 1, jj]
            else:
                lim = Ca[tt, jj] - k_atr * a_[tt, jj]
                fill, price = np.zeros(len(tt), bool), np.full(len(tt), np.nan)
                for d in range(1, 6):
                    hit = ~fill & (px[2][tt + d, jj] <= lim)
                    price[hit] = np.minimum(lim, Oa[tt + d, jj])[hit]
                    fill |= hit
            r = np.where(fill, end / price - 1 - COST, 0.0)
            nxt = end / Oa[tt + 1, jj] - 1 - COST
            for label, (a, z) in PERIODS.items():
                w = (years[tt] >= a) & (years[tt] <= z) & np.isfinite(nxt) & np.isfinite(r)
                rows.append({"sell after": h, "order": "next open" if k_atr is None else f"limit {k_atr} ATR under the close, 5 sessions", "period": label, "signals": int(w.sum()),
                             "filled %": 100 * fill[w].mean(), "avg % of the filled": 100 * r[w & fill].mean(), "avg % a signal": 100 * r[w].mean(),
                             "what the missed ones made %": 100 * nxt[w & ~fill].mean() if (w & ~fill).any() else np.nan})
    show("Waiting for a lower price, top 20", pd.DataFrame(rows), 2)
    print(f"dips {time.time() - t0:.0f}s", file=sys.stderr)

    # ------------------------------------------------------------- 4. results days
    col = {s: j for j, s in enumerate(C.columns)}
    ear, since, pre, big_day = (np.full(Ca.shape, np.nan) for _ in range(4))
    rz, sd = (resid.to_numpy()), rv.to_numpy()
    n_ev = 0
    for d, s in results[["date", "symbol"]].itertuples(index=False):
        j = col.get(s)
        t = int(idx.searchsorted(d))
        if j is None or t < 60 or t + 1 >= T or not np.isfinite(sd[t - 1, j]):
            continue
        n_ev += 1
        ear[t + 1, j] = (rz[t, j] + rz[t + 1, j]) / (sd[t - 1, j] * 2 ** .5)
        pre[t - 1, j] = rz[t - 10:t, j].sum()
        big_day[t, j] = max(abs(rz[t, j]), abs(rz[t + 1, j])) / sd[t - 1, j]
    print(f"\n{n_ev} results days matched to prices.")
    k0 = np.isfinite(ear) & inside
    cond = {"results move under -3 sigma": k0 & (ear <= -3), "-3 to -1.5": k0 & (ear > -3) & (ear <= -1.5), "-1.5 to 1.5": k0 & (ear > -1.5) & (ear < 1.5),
            "1.5 to 3": k0 & (ear >= 1.5) & (ear < 3), "over 3 sigma": k0 & (ear >= 3),
            "over 1.5 and in the top half of the ranking": k0 & (ear >= 1.5) & (Ed > .5), "under -1.5 and in the top half of the ranking": k0 & (ear <= -1.5) & (Ed > .5)}
    rows = []
    for name, k in cond.items():
        rows += grouped(name, k, exd, rawd, years, (5, 10, 21, 63))
    show("After quarterly results, by the move on the results day and the day after", pd.DataFrame(rows), 2, "Bought at the open two sessions after the results.")
    rows = []
    good = {"any stock with results": k0, "move over 1.5": k0 & (ear >= 1.5), "over 1.5, top half": k0 & (ear >= 1.5) & (Ed > .5), "over 1.5, top 30%": k0 & (ear >= 1.5) & (Ed > .7),
            "over 1.5, bottom half": k0 & (ear >= 1.5) & (Ed <= .5), "over 3, top half": k0 & (ear >= 3) & (Ed > .5), "under -1.5": k0 & (ear <= -1.5)}
    month = pd.PeriodIndex(idx, freq="M").asi8
    for name, k in good.items():
        for h in (10, 21, 42, 63):
            f_ = fwd[h] if h in fwd else fx.forward_returns(p, h).where(u.notna())
            x, e = f_.to_numpy() - COST, f_.sub(f_.mean(axis=1), axis=0).to_numpy()
            for label, (a, z) in PERIODS.items():
                w = k & ((years >= a) & (years <= z))[:, None] & np.isfinite(x)
                if w.sum() < 60:
                    continue
                v, by = x[w], pd.Series(e[w]).groupby(month[np.nonzero(w)[0]]).mean()  # one number a month: seasons are not independent trades
                rows.append({"trade": name, "hold": h, "period": label, "trades": int(w.sum()), "avg net %": 100 * v.mean(), "median %": 100 * np.median(v), "profitable %": 100 * (v > 0).mean(),
                             "worst tenth %": 100 * np.quantile(v, .1), "best tenth %": 100 * np.quantile(v, .9), "excess %": 100 * e[w].mean(), "months": len(by), "t by month": by.mean() / by.std() * len(by) ** .5})
    show("Results trades after costs", pd.DataFrame(rows), 1)
    rows = []
    for label, (a, z) in PERIODS.items():
        w = ((years >= a) & (years <= z))[:, None] & inside
        x, b = pre[w & np.isfinite(pre)], big_day[w & np.isfinite(big_day)]
        if len(x):
            rows.append({"period": label, "results days": len(x), "excess over the 10 sessions before %": 100 * x.mean(), "up before %": 100 * (x > 0).mean(),
                         "typical results move, sigmas": np.median(b), "over 3 sigma %": 100 * (b > 3).mean()})
    show("Around the results day", pd.DataFrame(rows), 2)
    fresh = pd.DataFrame(ear, index=idx, columns=C.columns).ffill(limit=60)
    rows = []
    x = fx.ranks(fresh.loc[dates], u.loc[dates]).to_numpy()
    for label, (a, z) in PERIODS.items():
        w = (dyears >= a) & (dyears <= z)
        for h in (21, 63):
            y = fwd[h].loc[dates].rank(axis=1, pct=True).to_numpy()
            ic, both = row_corr(x, y), row_corr(np.nan_to_num(x) * .25 + E, y)
            rows.append({"period": label, "hold": h, "results move: IC": 100 * np.nanmean(ic[w]), "t": nw_t(ic[w], h // STEP), "ensemble IC": 100 * np.nanmean(row_corr(E, y)[w]),
                         "ensemble plus results move: IC": 100 * np.nanmean(both[w])})
    show("The results move as a signal for the 60 sessions that follow", pd.DataFrame(rows), 1)

    # ------------------------------------------------------------- 5. the US list
    if not DEMO:
        try:
            us_table()
        except Exception as e:
            print(f"\nUS test failed: {e}")
    print(f"\nFinished in {time.time() - t0:.0f}s.")


def us_table():
    """The classic composite on today's 86 US large caps: no fitting, but the
    list was drawn up today, so past winners are over-represented."""
    import yfinance as yf

    from quantscreener.universe import US_LARGE_CAP
    d = yf.download(list(US_LARGE_CAP), start="2012-01-01", auto_adjust=True, progress=False, threads=True)
    p = {k.lower(): d[k] for k in ("Open", "High", "Low", "Close", "Volume")}
    p["value"] = p["close"] * p["volume"]
    f = fx.features(p)
    dates = p["close"].index[260::STEP]
    y = dates.year.to_numpy()
    R = {k: fx.ranks(v.loc[dates]).to_numpy() for k, v in f.items()}
    sets = {"classic composite": np.nanmean(np.stack([R[k] for k in CLASSIC]), axis=0), "momentum": np.nanmean(np.stack([R[k] for k in ("mom_12_1", "mom_6_1", "trend_200")]), axis=0),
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


if __name__ == "__main__":
    main()
