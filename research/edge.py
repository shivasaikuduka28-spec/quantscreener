"""Which stock signals have paid in India, after costs, on a list that includes
the losers?

The rules were fixed before any result was seen:
* Universe: on each day, the 300 most-traded NSE companies known at that time
  (six-month median traded value, set monthly, a year of history), taken from
  NSE's own daily files, so stocks that later collapsed, merged or were delisted
  are included.
* A signal uses data up to a day's close; the trade starts at the next open.
  A round trip costs 0.25%.
* Signals, their signs and the horizons (5, 10, 21 and 63 sessions) come from
  published research, not from this data. Combined models are refitted every
  January on earlier years only.
* Choices are made on 2013-2023. 2024-2026 is the confirmation period: it is
  reported next to it and decides nothing.
"""
from __future__ import annotations

import os
import sys
import time
import warnings
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pd.set_option("display.width", 250, "display.max_columns", 40, "display.max_rows", 300)

from quantscreener.data import nse_equity as ne  # noqa: E402
from quantscreener.equity import factors as fx  # noqa: E402

warnings.filterwarnings("ignore", message="Mean of empty slice")
COST = 0.0025
H = (5, 10, 21, 63)
STEP = 5  # look at the list once a week
PERIODS = {"2013-19": ("2013", "2019"), "2020-23": ("2020", "2023"), "2024-26": ("2024", "2026")}
# Left out of the fitted models. Industries come from today's index lists, so a
# company without one has since shrunk or gone: a tree model reads that blank as
# a warning nobody had at the time (the first run of this study did).
HINDSIGHT = ("industry_mom",)
CLASSIC = ("mom_risk", "mom_resid", "high_52w", "low_vol", "no_lottery")


def show(title: str, df: pd.DataFrame, digits: int = 2, note: str = ""):
    print(f"\n### {title}\n" + (f"\n{note}\n" if note else "") + "\n```")
    print(df.to_string(index=False, float_format=lambda v: f"{v:,.{digits}f}"))
    print("```", flush=True)


def nw_t(x: np.ndarray, lag: int) -> float:
    """t-statistic of a mean when neighbouring observations overlap (Newey-West)."""
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 10:
        return np.nan
    e = x - x.mean()
    s = (e @ e) / len(x)
    for k in range(1, lag + 1):
        s += 2 * (1 - k / (lag + 1)) * (e[k:] @ e[:-k]) / len(x)
    return float(x.mean() / np.sqrt(max(s, 1e-18) / len(x)))


def row_corr(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ok = np.isfinite(a) & np.isfinite(b)
    n = ok.sum(1)
    a, b = np.where(ok, a, 0.0), np.where(ok, b, 0.0)
    ma, mb = a.sum(1) / np.maximum(n, 1), b.sum(1) / np.maximum(n, 1)
    da, db = np.where(ok, a - ma[:, None], 0), np.where(ok, b - mb[:, None], 0)
    den = np.sqrt((da ** 2).sum(1) * (db ** 2).sum(1))
    return np.where((n >= 30) & (den > 0), (da * db).sum(1) / np.where(den > 0, den, 1), np.nan)


def load(start: int = 2012):
    """Adjusted panels, the point-in-time universe and each stock's industry."""
    if os.environ.get("EDGE_DEMO"):
        return demo()
    arc = ne.EquityArchive(os.environ.get("HISTORY_DIR", "run/nse_history"))
    arc.update(date(start, 1, 1), workers=8, log_fn=lambda m: print(m, file=sys.stderr))
    p, u = ne.history(arc, date(start, 1, 1), 300)
    return p, u, industries()


def industries() -> pd.Series:
    import httpx
    out = {}
    from quantscreener.data.nse_indices import parse
    for f in ("ind_niftytotalmarket_list.csv", "ind_nifty500list.csv"):
        try:
            t = httpx.get(f"https://nsearchives.nseindia.com/content/indices/{f}", headers=ne.HEADERS, timeout=30, follow_redirects=True).text
            for r in parse(t):
                out.setdefault(r["symbol"], r["industry"])
        except Exception as e:
            print(f, e, file=sys.stderr)
    return pd.Series(out, dtype=object)


def demo(n: int = 260, t: int = 2600, seed: int = 0):
    """Fake market with a small planted momentum effect, to test this script."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2016-01-01", periods=t)
    syms = [f"S{i:03d}" for i in range(n)]
    ind = pd.Series({s: f"I{i % 12}" for i, s in enumerate(syms)})
    mkt = rng.normal(0.0004, 0.009, t)
    drift = np.zeros((t, n))
    for a in range(0, t, 125):
        drift[a:a + 125] = rng.normal(0, 0.0012, n)  # half-year trends: momentum pays
    r = mkt[:, None] * rng.uniform(0.6, 1.5, n) + drift + rng.normal(0, 1, (t, n)) * rng.uniform(0.01, 0.03, n)
    c = 100 * np.exp(np.cumsum(r, 0))
    o = c * np.exp(-r * 0.5)
    f = lambda x: pd.DataFrame(x, index=days, columns=syms)
    p = {"close": f(c), "open": f(o), "high": f(np.maximum(o, c) * 1.006), "low": f(np.minimum(o, c) * 0.994),
         "value": f(rng.lognormal(18, 1, (t, n)) * rng.lognormal(0, 1, n)), "delivery": f(rng.uniform(20, 70, (t, n))),
         "raw_close": f(c)}
    p["volume"] = p["value"] / p["close"]
    return p, ne.liquid_universe(p, 200), ind


def trades(p, sig_dates, picks, days_ahead=126):
    """Price paths after each (date, stock) pick: arrays trade x day."""
    idx = p["close"].index
    pos = {d: i for i, d in enumerate(idx)}
    cols = {s: j for j, s in enumerate(p["close"].columns)}
    ti = np.array([pos[d] for d in sig_dates])
    ci = np.array([cols[s] for s in picks])
    keep = ti + 2 < len(idx)
    ti, ci = ti[keep], ci[keep]
    k = np.arange(1, days_ahead + 1)
    ij = np.minimum(ti[:, None] + k, len(idx) - 1)
    valid = ti[:, None] + k < len(idx)
    cl = p["close"].ffill().to_numpy()
    g = {}
    for name in ("open", "high", "low"):
        a = p[name].to_numpy()
        a = np.where(np.isfinite(a), a, cl)  # no trade that day: the last price stands
        g[name] = a[ij, ci[:, None]]
    g["close"] = cl[ij, ci[:, None]]
    return g, valid, ti, ci, keep


def simulate(g, valid, max_days, stop=None, target=None, trail=None, below=None):
    """Exit each trade at its stop, target, trailing stop, on a close under a
    moving line, or after max_days. A day that touches stop and target counts
    as the stop; gaps fill at the open. Returns (net return, days held, reason)."""
    n = len(g["open"])
    entry = g["open"][:, 0]
    done = np.zeros(n, bool)
    ret, held, why = np.full(n, np.nan), np.zeros(n, int), np.full(n, "      ", dtype=object)
    st = np.full(n, -np.inf) if stop is None else stop.copy()
    hi = entry.copy()

    def close_out(mask, px, d, reason):
        nonlocal done
        m = mask & ~done
        ret[m], held[m], why[m] = px[m] / entry[m] - 1 - COST, d + 1, reason
        done = done | m
    for d in range(max_days):
        live = valid[:, d]
        o, h, lo, c = g["open"][:, d], g["high"][:, d], g["low"][:, d], g["close"][:, d]
        if stop is not None or trail is not None:
            close_out(live & (lo <= st), np.minimum(st, o), d, "stop")
        if target is not None:
            close_out(live & (h >= target), np.maximum(target, o), d, "target")
        if below is not None:
            close_out(live & (c < below[:, d]), c, d, "trend")
        if d == max_days - 1:
            close_out(live, c, d, "time")
        if trail is not None:
            hi = np.maximum(hi, h)
            st = np.maximum(st, hi - trail)
    return ret, held, why


def main():
    t0 = time.time()
    p, u, ind = load()
    ever = u.columns[u.notna().any()]
    p = {k: v[ever] for k, v in p.items()}
    u = u[ever]
    C = p["close"]
    print(f"# Which signals have paid?\n\n{len(ever)} different companies were in the liquid 300 at some time; {C.index[0].date()} to "
          f"{C.index[-1].date()}; industry known for {100 * ind.reindex(ever).notna().mean():.0f}%.")
    feats = fx.features(p, ind, u)
    print(f"{len(feats)} signals computed in {time.time() - t0:.0f}s", file=sys.stderr)
    fwd = {h: fx.forward_returns(p, h).where(u.notna()) for h in H}
    dates = C.index[260::STEP]
    big = u <= 100
    per = pd.Series("", index=dates)
    for name, (a, b) in PERIODS.items():
        per[(dates >= a) & (dates <= f"{b}-12-31")] = name
    choose = (dates < "2024").astype(bool)

    # ------------------------------------------------------------- base rates
    mret = {h: fwd[h].loc[dates].mean(axis=1) for h in H}
    rows = []
    for h in H:
        y = fwd[h].loc[dates]
        for name in PERIODS:
            z = y[per == name].stack().dropna()
            if len(z):
                rows.append({"hold": h, "period": name, "trades": len(z), "avg net %": 100 * (z.mean() - COST), "median net %": 100 * (z.median() - COST),
                             "profitable %": 100 * (z > COST).mean(), "weeks the average stock rose %": 100 * (mret[h][per == name] > 0).mean()})
    show("Base rates: buying any stock in the universe", pd.DataFrame(rows), 1, "What a signal has to beat.")

    # ------------------------------------------------------------- single signals
    yr = {h: fwd[h].loc[dates].rank(axis=1, pct=True).to_numpy() for h in H}
    F = {k: fx.ranks(v.loc[dates], u.loc[dates]) for k, v in feats.items()}
    rows = []
    for k, x in F.items():
        r = {"signal": k}
        for h in H:
            ic = row_corr(x.to_numpy(), yr[h])
            lag = max(int(np.ceil(h / STEP)) - 1, 0)
            r[f"IC{h}"], r[f"t{h}"] = 100 * np.nanmean(ic[choose]), nw_t(ic[choose], lag)
            r[f"new{h}"] = 100 * np.nanmean(ic[~choose])
        top = x.to_numpy() >= 0.3
        for h in (10, 21, 63):
            ex = np.where(top, fwd[h].loc[dates].sub(mret[h], axis=0).to_numpy(), np.nan)
            e = np.nanmean(ex, axis=1)
            r[f"top5th{h}"], r[f"newtop{h}"] = 100 * np.nanmean(e[choose]), 100 * np.nanmean(e[~choose])
        rows.append(r)
    t = pd.DataFrame(rows).sort_values("t21", ascending=False)
    show("Single signals", t, 1, "IC = rank correlation x100 with the return over the next 5, 10, 21 or 63 sessions in 2013-23, t = its t-statistic; "
         "`new` = the same in 2024-26. top5th = average excess return % of the best fifth over the average stock, before costs.")

    # large caps only
    rows = []
    fb = fwd[21].loc[dates].where(big.loc[dates])
    for k, v in feats.items():
        x = fx.ranks(v.loc[dates].where(big.loc[dates])).to_numpy()
        r = {"signal": k}
        for h in (10, 21, 63):
            ic = row_corr(x, fwd[h].loc[dates].where(big.loc[dates]).rank(axis=1, pct=True).to_numpy())
            r[f"IC{h}"], r[f"t{h}"], r[f"new{h}"] = 100 * np.nanmean(ic[choose]), nw_t(ic[choose], max(int(np.ceil(h / STEP)) - 1, 0)), 100 * np.nanmean(ic[~choose])
        rows.append(r)
    show("Single signals, the 100 most-traded companies only", pd.DataFrame(rows).sort_values("t21", ascending=False), 1)

    # ------------------------------------------------------------- combined models, walk-forward
    from sklearn.ensemble import HistGradientBoostingRegressor
    from sklearn.linear_model import Ridge
    names = [k for k in F if k not in HINDSIGHT]
    X = np.stack([F[k].to_numpy(dtype="float32") for k in names], axis=2)  # date x stock x signal
    inU = u.loc[dates].notna().to_numpy()
    scores: dict[tuple, np.ndarray] = {}
    classic = np.nanmean(np.stack([F[k].to_numpy() for k in CLASSIC]), axis=0)
    legacy = np.nansum(np.stack([0.4 * F["mom_12_1"].to_numpy(), 0.3 * F["mom_3"].to_numpy(), 0.3 * F["trend_200"].to_numpy()]), axis=0)
    years = range(max(dates[0].year + 3, 2016), dates[-1].year + 1)
    imp = {}
    for h in (10, 21, 63):
        Y = fwd[h].loc[dates].rank(axis=1, pct=True).to_numpy() - 0.5
        lin, tree = np.full(inU.shape, np.nan), np.full(inU.shape, np.nan)
        for y in years:
            first = pd.Timestamp(year=y, month=1, day=1)
            known = np.array([C.index.get_loc(d) + h < C.index.searchsorted(first) for d in dates])  # outcome known before January
            tr = known[:, None] & inU & np.isfinite(Y)
            te = (dates.year == y)[:, None] & inU
            if tr.sum() < 5000 or not te.any():
                continue
            A, B = X[tr], X[te]
            use = [j for j in range(A.shape[1]) if len(np.unique(A[:, j][np.isfinite(A[:, j])][:20000])) > 20]
            A, B = A[:, use], B[:, use]  # e.g. delivery is not on file before 2020
            r = Ridge(alpha=2000.0).fit(np.nan_to_num(A), Y[tr])
            lin[te] = r.predict(np.nan_to_num(B))
            g = HistGradientBoostingRegressor(max_iter=250, learning_rate=0.04, max_leaf_nodes=12, min_samples_leaf=800,
                                              l2_regularization=20.0, max_features=0.4, random_state=0).fit(A, Y[tr])
            tree[te] = g.predict(B)
            imp[h] = pd.Series(r.coef_, index=[names[j] for j in use]).reindex(names)
        rk = lambda a: pd.DataFrame(a).rank(axis=1, pct=True).to_numpy()
        scores[("linear", h)], scores[("trees", h)] = rk(lin), rk(tree)
        scores[("blend", h)] = rk(rk(lin) + rk(tree))
        ok = np.isfinite(lin)
        scores[("classic", h)] = rk(np.where(ok, classic, np.nan))
        scores[("legacy momentum leg", h)] = rk(np.where(ok, legacy, np.nan))
        print(f"models for {h} sessions done at {time.time() - t0:.0f}s", file=sys.stderr)
    show("Ridge weights in the last fit (x1000)", pd.DataFrame({h: 1000 * v for h, v in imp.items()}).reset_index(names="signal").sort_values(21, ascending=False), 1)

    # the state of the market, known at each date's close
    ew = (1 + np.log(C).diff().where(u.shift().notna()).clip(-0.2, 0.2).mean(axis=1).fillna(0)).cumprod()
    above = lambda n: (ew > ew.rolling(n).mean()).reindex(dates).to_numpy()
    b50 = (C > C.rolling(50).mean()).where(u.notna()).astype(float).mean(axis=1).reindex(dates).to_numpy()
    weak = ~above(200) | (b50 < 0.35)
    group = [ind.get(s, s) for s in C.columns]

    def best(order, n, cap):
        """The n best-ranked, at most `cap` from one industry."""
        out, used = [], {}
        for j in order:
            if cap and used.get(group[j], 0) >= cap:
                continue
            used[group[j]] = used.get(group[j], 0) + 1
            out.append(int(j))
            if len(out) == n:
                break
        return set(out)
    rows, port = [], []
    for (m, h), s in scores.items():
        y = fwd[h].loc[dates]
        ya, mr = y.to_numpy(), mret[h].to_numpy()
        ic = row_corr(s, yr[h])
        lag = max(int(np.ceil(h / STEP)) - 1, 0)
        has = np.isfinite(s).any(1)
        r = {"model": m, "hold": h, "IC": 100 * np.nanmean(ic[choose & has]), "t": nw_t(ic[choose & has], lag),
             "IC 2024-26": 100 * np.nanmean(ic[~choose & has]), "t 24-26": nw_t(ic[~choose & has], lag)}
        rows.append(r)
        order = np.argsort(-np.where(np.isfinite(s) & np.isfinite(ya), s, -np.inf), axis=1)[:, :120]
        gap = max(h // STEP, 1)
        variants = [(10, 0, False), (20, 0, False)] + ([(10, 2, False), (20, 3, False), (10, 2, True)] if m in ("blend", "classic", "linear") else [])
        for n, cap, timed in variants:
            sel = [best(order[i], n, cap) if has[i] and np.isfinite(ya[i]).sum() > 50 else None for i in range(len(dates))]
            net, exc, win, beat = np.full(len(dates), np.nan), np.full(len(dates), np.nan), [], []
            for i, q in enumerate(sel):
                if not q:
                    continue
                if timed and weak[i]:
                    net[i], exc[i] = 0.0, -mr[i]
                    continue
                q = list(q)
                prev = sel[i - gap] if i >= gap and not (timed and weak[i - gap]) else None
                turn = 1.0 if not prev else len(set(q) - prev) / n
                net[i] = ya[i, q].mean() - COST * turn
                exc[i] = net[i] - mr[i]
                win.append((per.iloc[i], (ya[i, q] > COST).mean())), beat.append((per.iloc[i], (ya[i, q] - COST > mr[i]).mean()))
            for name in PERIODS:
                k = (per == name).to_numpy() & np.isfinite(net)
                if k.sum() < 10:
                    continue
                cg = [np.prod(1 + net[k][o::gap]) ** (250 / h / len(net[k][o::gap])) - 1 for o in range(gap)]
                cb = [np.prod(1 + mr[k][o::gap]) ** (250 / h / len(mr[k][o::gap])) - 1 for o in range(gap)]
                dd = [(np.cumprod(1 + net[k][o::gap]) / np.maximum.accumulate(np.cumprod(1 + net[k][o::gap])) - 1).min() for o in range(gap)]
                rule = f"{n} names" + (f", {cap} an industry" if cap else "") + (", cash if weak" if timed else "")
                port.append({"model": m, "hold": h, "rule": rule, "period": name, "CAGR %": 100 * np.mean(cg), "universe %": 100 * np.mean(cb), "max drawdown %": 100 * np.mean(dd),
                             "excess per trade %": 100 * np.nanmean(exc[k]), "t": nw_t(exc[k], lag), "periods ahead %": 100 * (exc[k] > 0).mean(),
                             "trades profitable %": 100 * np.mean([w for q, w in win if q == name]), "beat average %": 100 * np.mean([w for q, w in beat if q == name])})
    show("Combined models, refitted yearly on the past only: ranking skill", pd.DataFrame(rows), 1)
    show("The best-ranked names as a portfolio, after costs", pd.DataFrame(port).sort_values(["hold", "rule", "model", "period"]), 1,
         "Weak market = the average stock below its 200-day line, or fewer than 35% of stocks above their 50-day line.")

    # ------------------------------------------------------------- market regime
    reg = {"weak (the two rules above)": weak, "not weak": ~weak, "market above its 200-day average": above(200), "market below its 200-day average": ~above(200),
           "above 200-day, below 50-day": above(200) & ~above(50), "above both": above(200) & above(50), "below both": ~above(200) & ~above(50),
           "under 35% of stocks above their 50-day": b50 < 0.35, "35-65% of stocks above": (b50 >= 0.35) & (b50 < 0.65), "over 65% of stocks above": b50 >= 0.65}
    rows = []
    for h, m in ((10, "blend"), (21, "blend"), (63, "blend")):
        s = scores[(m, h)]
        ya = fwd[h].loc[dates].to_numpy()
        order = np.argsort(-np.where(np.isfinite(s) & np.isfinite(ya), s, -np.inf), axis=1)[:, :20]
        ok = np.isfinite(s).any(1) & (np.isfinite(ya).sum(1) > 50)
        topr = np.take_along_axis(ya, order, 1)
        for name, mask in reg.items():
            for label, w in (("2013-23", choose), ("2024-26", ~choose)):
                k = mask & w & ok
                if k.sum() < 8:
                    continue
                rows.append({"hold": h, "regime": name, "period": label, "weeks": int(k.sum()), "average stock %": 100 * np.nanmean(ya[k]) - 100 * COST,
                             "any stock profitable %": 100 * np.nanmean(np.where(np.isfinite(ya[k]), ya[k] > COST, np.nan)),
                             "top 20 net %": 100 * topr[k].mean() - 100 * COST, "top 20 profitable %": 100 * (topr[k] > COST).mean(),
                             "top 20 minus average %": 100 * (topr[k].mean() - np.nanmean(ya[k]))})
    show("Does the state of the market matter?", pd.DataFrame(rows), 1, "Known at the time of the signal. Net of costs.")

    # ------------------------------------------------------------- calibration by decile
    rows = []
    for h in (10, 21, 63):
        s, ya = scores[("blend", h)], fwd[h].loc[dates].to_numpy()
        ex = ya - mret[h].to_numpy()[:, None]
        for label, w in (("2013-23", choose), ("2024-26", ~choose)):
            for lo in (0.0, 0.1, 0.3, 0.5, 0.7, 0.8, 0.9, 0.95):
                hi = {0.0: .1, .1: .3, .3: .5, .5: .7, .7: .8, .8: .9, .9: .95, .95: 1.01}[lo]
                k = (s > lo) & (s <= hi) & np.isfinite(ya) & w[:, None]
                if k.sum() > 200:
                    rows.append({"hold": h, "period": label, "score from": 100 * lo, "to": min(100 * hi, 100), "trades": int(k.sum()), "profitable %": 100 * (ya[k] > COST).mean(),
                                 "avg net %": 100 * (ya[k].mean() - COST), "beat average stock %": 100 * (ex[k] > COST).mean(), "excess %": 100 * (ex[k].mean() - COST)})
    show("What each score has meant (blend model, out of sample)", pd.DataFrame(rows), 1)

    # ------------------------------------------------------------- trade plans
    tr = pd.concat([p["high"] - p["low"], (p["high"] - C.shift()).abs(), (p["low"] - C.shift()).abs()]).groupby(level=0).max()
    atr = tr.ewm(alpha=1 / 14, adjust=False).mean()
    vol20 = np.log(C).diff().rolling(20).std()
    ema20, ema50 = C.ewm(span=20, adjust=False).mean(), C.ewm(span=50, adjust=False).mean()
    low20 = p["low"].rolling(20).min()
    rng = np.random.default_rng(7)
    rows = []
    groups = {}
    s = scores[("blend", 21)]
    ok = np.isfinite(s).any(1)
    order = np.argsort(-np.where(np.isfinite(s), s, -np.inf), axis=1)[:, :20]
    groups["top 20"] = [(dates[i], C.columns[j]) for i in range(len(dates)) if ok[i] for j in order[i]]
    groups["any 20"] = [(dates[i], C.columns[j]) for i in range(len(dates)) if ok[i] for j in rng.choice(np.where(inU[i])[0], 20, replace=False)]
    for gname, tk in groups.items():
        g, valid, ti, ci, keep = trades(p, [d for d, _ in tk], [x for _, x in tk])
        at = lambda fr: fr.to_numpy()[ti, ci]
        px, a, v = at(C.ffill()), at(atr), at(vol20)
        e = g["open"][:, 0]
        lo = np.maximum(np.minimum(at(ema20), px - 0.5 * a), px - 1.5 * a)
        old_stop = np.maximum(np.minimum(lo - 1.5 * a, at(low20) - 0.25 * a), px * 0.85)
        old_tgt = px * np.exp(v * np.sqrt(10))
        line50 = np.stack([ema50.to_numpy()[np.minimum(ti + k, len(C) - 1), ci] for k in range(1, 127)], axis=1)
        plans = {
            "published plan: +1 sigma target, stop, 10 sessions": dict(max_days=10, stop=old_stop, target=old_tgt),
            "hold 10, no stop": dict(max_days=10), "hold 21, no stop": dict(max_days=21), "hold 63, no stop": dict(max_days=63),
            "hold 21, stop 2.5 ATR": dict(max_days=21, stop=e - 2.5 * a), "hold 63, stop 2.5 ATR": dict(max_days=63, stop=e - 2.5 * a),
            "hold 63, stop 4 ATR": dict(max_days=63, stop=e - 4 * a),
            "hold 126, trailing stop 4 ATR": dict(max_days=126, stop=e - 4 * a, trail=4 * a),
            "until it closes under its 50-day line, 126 at most": dict(max_days=126, below=line50),
        }
        yrs = np.array([d.year for d, _ in np.array(tk, dtype=object)[keep]])
        ewl = ew.to_numpy()
        for pn, kw in plans.items():
            ret, held, why = simulate(g, valid, **kw)
            mk = ewl[np.minimum(ti + held, len(ewl) - 1)] / ewl[ti] - 1
            for label, w in (("2013-23", yrs < 2024), ("2024-26", yrs >= 2024)):
                k = w & np.isfinite(ret)
                if k.sum() < 100:
                    continue
                r = ret[k]
                rows.append({"group": gname, "plan": pn, "period": label, "trades": int(k.sum()), "profitable %": 100 * (r > 0).mean(), "avg net %": 100 * r.mean(),
                             "avg win %": 100 * r[r > 0].mean(), "avg loss %": 100 * r[r <= 0].mean(), "days": held[k].mean(), "net % per 21 days": 100 * r.mean() / held[k].mean() * 21,
                             "vs average stock %": 100 * (r - mk[k]).mean(), "target %": 100 * (why[k] == "target").mean(), "stop %": 100 * (why[k] == "stop").mean()})
    show("What happens to a trade under different plans", pd.DataFrame(rows), 1, "Entry at the next open, costs paid. `any 20` = 20 random stocks from the universe on the same days.")
    print(f"\nFinished in {time.time() - t0:.0f}s.")


if __name__ == "__main__":
    main()
