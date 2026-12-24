"""What happens after a shock, and does the swing rule work on data it was not
tuned on? Same universe, costs and periods as edge.py."""
from __future__ import annotations

import os
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from edge import COST, PERIODS, load, nw_t, show  # noqa: E402

from quantscreener.equity import factors as fx  # noqa: E402
from quantscreener.equity import swing  # noqa: E402

PSU_BANKS = ("SBIN PNB BANKBARODA CANBK UNIONBANK BANKINDIA INDIANB CENTRALBK IOB UCOBANK MAHABANK PSB ANDHRABANK SYNDIBANK ORIENTBANK "
             "CORPBANK ALBK DENABANK VIJAYABANK UNITEDBNK IDBI SBBJ MYSOREBANK SBT").split()
FWD = (5, 10, 21, 63)


def table(events: dict[str, np.ndarray], excess: dict[int, np.ndarray], raw: dict[int, np.ndarray], years: np.ndarray, digits=2):
    """Average return after each kind of event, in excess of the average stock.
    t-statistics use one number a day, so fifty stocks hit on one day count once."""
    rows = []
    for name, ev in events.items():
        for label, (a, b) in PERIODS.items():
            w = (years >= int(a)) & (years <= int(b))
            e = ev & w[:, None]
            r = {"after": name, "period": label, "events": int(e.sum()), "days": int(e.any(1).sum())}
            for h in FWD:
                x = np.where(e & np.isfinite(excess[h]), excess[h], np.nan)
                daily = np.nanmean(x, axis=1) if e.any() else np.array([])
                d = daily[np.isfinite(daily)]
                r[f"{h}d excess %"] = 100 * np.nanmean(x) if np.isfinite(x).any() else np.nan
                r[f"t{h}"] = nw_t(d, 3) if len(d) >= 10 else np.nan
            z = np.where(e, raw[10], np.nan)
            r["10d up %"] = 100 * np.nanmean(np.where(np.isfinite(z), z > COST, np.nan)) if np.isfinite(z).any() else np.nan
            rows.append(r)
    return pd.DataFrame(rows)


def main():
    t0 = time.time()
    p, u, ind = load()
    C = p["close"]
    years = C.index.year.to_numpy()
    inU = u.notna()
    lr = np.log(C.ffill(limit=5)).diff()
    m = lr.where(u.shift().notna()).clip(-.2, .2).mean(axis=1)
    fwd = {h: fx.forward_returns(p, h).where(inU) for h in FWD}
    raw = {h: v.to_numpy() for h, v in fwd.items()}
    excess = {h: v.sub(v.mean(axis=1), axis=0).to_numpy() for h, v in fwd.items()}
    base = {h: 100 * np.nanmean(np.where(np.isfinite(raw[10]), raw[10] > COST, np.nan)[years >= 2013]) for h in (10,)}
    print(f"# After a shock, and the swing rule\n\n{C.shape[1]} companies, {C.index[0].date()} to {C.index[-1].date()}. "
          f"Over any 10 sessions {base[10]:.0f}% of positions made money after costs.")

    # ---------------------------------------------------------------- single stocks
    mc = m - m.rolling(250, min_periods=200).mean()
    beta = lr.mul(mc, axis=0).rolling(250, min_periods=200).mean().div((mc * mc).rolling(250, min_periods=200).mean(), axis=0).clip(-1, 4)
    res = lr - beta.shift().mul(m, axis=0)
    z = (res / res.rolling(126, min_periods=100).std().shift()).where(inU).to_numpy()
    heavy = (p["value"] / p["value"].rolling(60, min_periods=40).median().shift()).to_numpy() >= 2.5
    ev = {"stock falls 3+ sigma, heavy volume": (z <= -3) & heavy, "stock falls 3+ sigma, ordinary volume": (z <= -3) & ~heavy,
          "stock jumps 3+ sigma, heavy volume": (z >= 3) & heavy, "stock jumps 3+ sigma, ordinary volume": (z >= 3) & ~heavy,
          "stock falls 5+ sigma": z <= -5, "stock jumps 5+ sigma": z >= 5}
    show("After a stock's own shock", table(ev, excess, raw, years), 1, "Return over the next 5 to 63 sessions, bought at the next open, minus the average stock's.")

    # ---------------------------------------------------------------- whole industries
    g = ind.reindex(C.columns).copy()
    g[[s for s in PSU_BANKS if s in g.index]] = "PSU banks"
    n = g[inU.any()].value_counts()
    names = [k for k, v in n.items() if v >= 6]
    rel = pd.DataFrame({k: lr.where(inU)[g.index[g == k]].mean(axis=1) for k in names}).sub(m, axis=0)
    zi = rel / rel.rolling(126, min_periods=100).std().shift()
    member = np.stack([(g == k).to_numpy() for k in names])

    def spread(mask: pd.DataFrame) -> np.ndarray:
        return (mask[names].to_numpy(float) @ member.astype(float) > 0) & inU.to_numpy()
    cum5 = rel.rolling(5).sum()
    s5 = cum5 / cum5.rolling(126, min_periods=100).std().shift()
    ev = {"industry falls 2.5+ sigma in a day": spread(zi <= -2.5), "industry falls 3.5+ sigma in a day": spread(zi <= -3.5),
          "industry falls 2%+ against the market in a day": spread(rel <= -.02), "industry falls 2+ sigma over 5 days": spread(s5 <= -2),
          "industry jumps 2.5+ sigma in a day": spread(zi >= 2.5), "industry rises 2+ sigma over 5 days": spread(s5 >= 2)}
    show("After a shock to a whole industry", table(ev, excess, raw, years), 1, "Every member of the industry, bought at the next open, minus the average stock.")
    if "PSU banks" in names:
        k = (g == "PSU banks").to_numpy()[None, :] & inU.to_numpy()
        ev = {"PSU banks fall 2%+ against the market in a day": k & (rel["PSU banks"] <= -.02).to_numpy()[:, None],
              "PSU banks, every other day": k & (rel["PSU banks"] > -.02).to_numpy()[:, None]}
        show("PSU banks only", table(ev, excess, raw, years), 1)

    # ---------------------------------------------------------------- the whole market
    ew = m.fillna(0).cumsum()
    rows = []
    mk = {h: fwd[h].mean(axis=1) for h in FWD}
    d5 = ew - ew.shift(5)
    s = d5 / d5.rolling(250, min_periods=200).std().shift()
    for name, w in (("market fell 2+ sigma in 5 days", s <= -2), ("market fell 1 to 2 sigma", (s <= -1) & (s > -2)), ("in between", (s > -1) & (s < 1)), ("market rose 1+ sigma", s >= 1)):
        for label, (a, b) in PERIODS.items():
            k = w.to_numpy() & (years >= int(a)) & (years <= int(b))
            rows.append({"after": name, "period": label, "days": int(k.sum()), **{f"average stock, next {h}d %": 100 * mk[h][k].mean() for h in FWD},
                         "10d up %": 100 * (mk[10][k] > COST).mean()})
    show("After a move of the whole market", pd.DataFrame(rows), 1)

    # ---------------------------------------------------------------- when to buy
    over = np.log(p["open"].shift(-1) / C).where(inU)
    comp = sum(fx.ranks(v, u) for k, v in fx.features(p, None, u).items() if k in ("mom_risk", "mom_resid", "high_52w", "low_vol", "no_lottery"))
    top = comp.rank(axis=1, pct=True) >= 0.93
    rows = [{"group": nm, "period": label, "overnight gap after the signal %": 100 * np.nanmean(x.to_numpy()[(years >= int(a)) & (years <= int(b))])}
            for nm, x in (("top 20 by the classic composite", over.where(top)), ("any stock", over)) for label, (a, b) in PERIODS.items()]
    show("Buying at the close or at the next open", pd.DataFrame(rows), 3, "A positive gap is what waiting for the next open costs.")
    print(f"shocks done at {time.time() - t0:.0f}s", file=sys.stderr)

    # ---------------------------------------------------------------- swing rule
    ti = np.arange(len(C))
    quarter = pd.Series(C.index.year * 4 + C.index.quarter, index=ti)
    starts = [int(q.index[0]) for _, q in quarter.groupby(quarter) if q.index[0] >= 400]
    sma = C.rolling(200, min_periods=160).mean()
    out = []
    for sym in C.columns[inU.iloc[starts].any()]:
        df = pd.DataFrame({k: p[k][sym] for k in ("open", "high", "low", "close")})
        first, lastv = df["close"].first_valid_index(), df["close"].last_valid_index()
        a0, a1 = C.index.get_loc(first), C.index.get_loc(lastv) + 1
        d = df.iloc[a0:a1].copy()
        d["close"] = d["close"].ffill()
        for k in ("open", "high", "low"):
            d[k] = d[k].fillna(d["close"])
        ch = swing.channel(d)
        arr = [d[k].to_numpy(float) for k in ("open", "high", "low", "close")] + [ch[k].to_numpy() for k in ("buy", "sell", "stop")]
        for q0, q1 in zip(starts, starts[1:] + [len(C)]):
            if not (inU.at[C.index[q0], sym]) or q0 - a0 < 300 or q0 >= a1:
                continue
            i0, i1 = q0 - a0, min(q1, a1) - a0
            # only trades closed before the quarter began are known then
            past = [t for t in swing.walk(*arr, i0 - swing.LOOKBACK, i0, COST) if t["at"] + t["days"] <= i0]
            h = swing.summary(past)
            passes = h["trades"] >= swing.MIN_TRADES and (h["win_rate"] or 0) >= swing.MIN_WIN and (h["avg_return_pct"] or 0) > 0
            up = d["close"].iloc[i0 - 1] > sma[sym].iloc[q0 - 1]
            for t in swing.walk(*arr, i0, i1, COST):
                out.append((C.index[a0 + t["at"]].year, passes, bool(up), t["ret"], t["days"], t["how"], C.index[a0 + t["at"]], sym))
    t = pd.DataFrame(out, columns=["year", "passes", "uptrend", "ret", "days", "how", "date", "symbol"])
    # what the average stock did from that open over the same number of sessions
    pos = C.index.get_indexer(t["date"])
    en = np.minimum(pos + t["days"].to_numpy() - 1, len(C) - 1)
    lvl = np.exp(ew.to_numpy())
    t["market"] = lvl[en] / lvl[np.maximum(pos - 1, 0)] - 1
    rows = []
    for name, w in (("listed by our rule (past year worked, uptrend)", t["passes"] & t["uptrend"]), ("past year worked, any trend", t["passes"]),
                    ("past year did not work", ~t["passes"]), ("every stock", t["ret"].notna())):
        for label, (a, b) in PERIODS.items():
            x = t[w & (t["year"] >= int(a)) & (t["year"] <= int(b))]
            if len(x) < 30:
                continue
            by_day = (x["ret"] - x["market"]).groupby(x["date"]).mean()
            rows.append({"stocks": name, "period": label, "trades": len(x), "won %": 100 * (x["ret"] > 0).mean(), "average net %": 100 * x["ret"].mean(),
                         "t": nw_t(x["ret"].groupby(x["date"]).mean().to_numpy(), 5), "average stock meanwhile %": 100 * x["market"].mean(), "excess %": 100 * (x["ret"] - x["market"]).mean(),
                         "t of excess": nw_t(by_day.to_numpy(), 5), "hit target %": 100 * (x["how"] == "target").mean(), "stopped %": 100 * (x["how"] == "stop").mean(),
                         "average days": x["days"].mean()})
    show("The Swing trades rule, out of sample", pd.DataFrame(rows), 2,
         "Stocks are chosen at each quarter's start on the year before, then traded with the same rule in the quarter that follows.")
    print(f"done at {time.time() - t0:.0f}s", file=sys.stderr)


if __name__ == "__main__":
    main()
