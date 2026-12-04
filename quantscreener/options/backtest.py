"""Backtest of the options desk on real NSE end-of-day option prices.

For each trading day T: the daily model, trained only on what was known at
T's close (overseas cues included only if their session had closed by then),
forecasts the Nifty close on the nearest weekly expiry 1-5 sessions ahead;
rank_strategies() ranks the candidate strategies against that day's real
closing premiums from the F&O bhavcopy; the top strategy is "traded" exactly
as the live paper ledger does (slippage against us on every leg, only if the
expected P&L after slippage is positive) and settled on the expiry-day close
net of costs. Every candidate strategy is also settled every day, so the
desk's picks can be compared with simply always trading one strategy.

Entry at the close, hold to expiry: no stop-losses or early exits, so this
measures the forecast's edge, not trade management.
"""
from __future__ import annotations

import logging
import math
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from ..features import daily_features
from ..models.backtest import walk_forward_quantiles
from .bhavcopy import FIRST_DAY, BhavcopyArchive, chain_for
from .strategies import COST_PER_LEG, rank_strategies

log = logging.getLogger(__name__)

HORIZONS = [1, 2, 3, 4, 5]


def fill(leg: dict) -> float:
    """Paper fill with slippage against us (same rule as the live ledger)."""
    prem = float(leg["premium"])
    slip = max(0.5, 0.01 * prem)
    return prem + slip if leg["side"] == "BUY" else max(prem - slip, 0.05)


def settle_pnl(legs: list[dict], settle: float, lot: int, cost: float) -> float:
    pts = 0.0
    for leg in legs:
        intrinsic = max(settle - leg["strike"], 0.0) if leg["type"] == "C" else max(leg["strike"] - settle, 0.0)
        pts += (1 if leg["side"] == "BUY" else -1) * (intrinsic - leg["fill"])
    return pts * lot - cost


def _stats(pnl: list[float], risk: list[float], days_span: float) -> dict:
    a = np.asarray(pnl, dtype=float)
    if not len(a):
        return {"trades": 0}
    eq = np.cumsum(a)
    dd = float((eq - np.maximum.accumulate(np.r_[0.0, eq])[1:]).min())
    per_year = len(a) / max(days_span / 365.0, 1e-9)
    return {
        "trades": int(len(a)), "win_rate": float((a > 0).mean()), "total_pnl": float(a.sum()),
        "avg_pnl": float(a.mean()), "median_pnl": float(np.median(a)), "worst": float(a.min()), "best": float(a.max()),
        "max_drawdown": dd, "return_on_risk": float(a.sum() / sum(risk)) if sum(risk) > 0 else None,
        "sharpe": float(a.mean() / a.std() * math.sqrt(per_year)) if a.std() > 0 else None,
    }


def backtest_days(svc, days: int, inputs=None) -> list[date]:
    """The trading days run() will rank (to download their files beforehand)."""
    idx = svc._complete_daily((inputs or svc._daily_inputs())[0])
    dates = list(idx.index.date)
    if not dates:
        return []
    first = max(FIRST_DAY, dates[-1] - timedelta(days=int(days * 1.6)))
    return [d for d in dates if d >= first][-days:]


def run(svc, days: int = 250, cache_dir: str | None = None, archive: BhavcopyArchive | None = None,
        log_fn=None, inputs=None) -> dict:
    """svc: the India IndexService (data, calendar, settings); inputs: its
    daily inputs if already fetched."""
    cal, s = svc.cal, svc.s
    archive = archive or BhavcopyArchive(cache_dir or s.cache_dir)
    idx, vix, cues = inputs or svc._daily_inputs()
    idx = svc._complete_daily(idx)
    if len(idx) < 700:
        return {"error": f"only {len(idx)} daily bars of history"}
    dates = list(idx.index.date)
    close = idx["close"]
    # features as known at each day's close: the trade is entered then
    cut = [pd.Timestamp(cal.session_close(d)) for d in dates]
    f = daily_features(idx, vix, cues, cut)
    v = svc._align_daily(vix, idx.index)
    first = max(FIRST_DAY, dates[-1] - timedelta(days=int(days * 1.6)))
    rows = [i for i, d in enumerate(dates) if d >= first][-days:]
    if not rows:
        return {"error": "no history inside the bhavcopy archive's range"}
    archive.prefetch([dates[r] for r in rows])
    if log_fn:
        log_fn(f"forecasting {len(rows)} days ({dates[rows[0]]} to {dates[rows[-1]]}) walk-forward...")
    # plain empirical quantiles: the coverage-safe widening of the displayed
    # bands would make buying options look better than it is
    fc = walk_forward_quantiles(f, close, v, HORIZONS, svc.daily_bpy, 20, rows, refit_every=21,
                                vol_model=s.daily_vol_model, conformal=False)
    by_date = {d: float(c) for d, c in zip(dates, close)}
    trades, base, missing, skipped, spot_gap = [], {}, 0, 0, []
    for n, r in enumerate(rows):
        T = dates[r]
        bc = archive.day(T)
        if bc is None:
            missing += 1
            continue
        expiries = sorted(e for e in set(bc["expiry"]) if e > T)
        if not expiries or r not in fc:
            skipped += 1
            continue
        E = expiries[0]
        h = len([d for d in cal.next_trading_days(T, 7) if d <= E])
        settle = by_date.get(E)
        if h not in fc[r] or settle is None:  # too far out, or not settled yet
            skipped += 1
            continue
        chain = chain_for(bc, E, spot=float(close.iloc[r]))
        if chain is None:
            skipped += 1
            continue
        spot_gap.append(abs(chain["spot"] / float(close.iloc[r]) - 1))
        lot = chain.get("lot_size") or s.nifty_lot_size
        t_years = (cal.session_close(E) - cal.session_close(T)).total_seconds() / (365 * 86400)
        carry = math.exp(s.risk_free_rate * t_years)
        q = {k: chain["spot"] * math.exp(x) * carry for k, x in fc[r][h].items()}
        res = rank_strategies(chain, q, lot, t_years)
        strikes = {row["strike"] for row in chain["rows"]}
        valid = [x for x in res["strategies"] if all(leg["strike"] in strikes for leg in x["legs"])]
        for rank, st in enumerate(valid):
            legs = [{**leg, "fill": fill(leg)} for leg in st["legs"]]
            slip = sum(abs(leg["fill"] - leg["premium"]) for leg in legs) * lot
            pnl = settle_pnl(legs, settle, lot, COST_PER_LEG * len(legs))
            risk = abs(st["max_loss_per_lot"]) + slip + COST_PER_LEG * len(legs)
            base.setdefault(st["name"], []).append((pnl, risk))
            if rank == 0:
                ev = st["expected_pnl_per_lot"] - slip
                trades.append({"date": T.isoformat(), "expiry": E.isoformat(), "sessions": h, "strategy": st["name"],
                               "spot": chain["spot"], "settle": settle, "lot": lot, "expected_pnl": ev,
                               "pnl": pnl, "risk": risk, "taken": ev > 0, "vol_view": res["vol_view"],
                               "legs": [{k: leg[k] for k in ("type", "strike", "side", "premium", "fill")} for leg in legs]})
        if log_fn and n % 50 == 0:
            log_fn(f"  {T}: {len(trades)} days ranked so far")
    if not trades:
        return {"error": "no day had both a bhavcopy and a settled expiry", "missing_days": missing,
                "failures": archive.failures[:5]}
    span = (date.fromisoformat(trades[-1]["date"]) - date.fromisoformat(trades[0]["date"])).days or 1
    taken = [t for t in trades if t["taken"]]
    out = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "start": trades[0]["date"], "end": trades[-1]["date"], "days_ranked": len(trades),
        "missing_days": missing, "skipped_days": skipped, "downloaded_files": archive.downloaded,
        "cost_per_leg": COST_PER_LEG, "vol_model": s.daily_vol_model,
        "underlying_vs_index_close": float(np.median(spot_gap)) if spot_gap else None,
        "desk": _stats([t["pnl"] for t in taken], [t["risk"] for t in taken], span),
        "desk_every_day": _stats([t["pnl"] for t in trades], [t["risk"] for t in trades], span),
        "expected_vs_realised": {"avg_expected": float(np.mean([t["expected_pnl"] for t in taken])) if taken else None,
                                 "avg_realised": float(np.mean([t["pnl"] for t in taken])) if taken else None},
        "by_sessions": {str(k): _stats([t["pnl"] for t in taken if min(t["sessions"], 3) == k],
                                       [t["risk"] for t in taken if min(t["sessions"], 3) == k], span)
                        for k in (1, 2, 3)},
        "picks": pd.Series([t["strategy"] for t in taken]).value_counts().to_dict() if taken else {},
        "always": {k: _stats([p for p, _ in v], [r for _, r in v], span) for k, v in base.items()},
        "trades": taken[-60:],
    }
    return out


def text(r: dict) -> str:
    """A readable summary for the CLI and the CI report."""
    if "error" in r:
        return f"options backtest: {r['error']}" + (f" (failures: {r.get('failures')})" if r.get("failures") else "")
    def line(name, st):
        if not st.get("trades"):
            return f"{name:<34} no trades"
        ror = st.get("return_on_risk")
        return (f"{name:<34} {st['trades']:>4} trades  win {100 * st['win_rate']:5.1f}%  total {st['total_pnl']:>11,.0f}  "
                f"avg {st['avg_pnl']:>8,.0f}  worst {st['worst']:>9,.0f}  max DD {st['max_drawdown']:>10,.0f}  "
                f"return on risk {('-' if ror is None else f'{100 * ror:+.1f}%')}")
    ev = r["expected_vs_realised"]
    lines = [
        f"Nifty weekly options, real NSE closing prices, {r['start']} to {r['end']} ({r['days_ranked']} days; "
        f"{r['missing_days']} without a file, {r['skipped_days']} skipped). P&L in INR per 1-lot position, after "
        f"slippage and {r['cost_per_leg']:.0f} per leg; entered at the close, settled at expiry.",
        line("Desk (top pick when EV > 0)", r["desk"]),
        line("Desk's top pick every day", r["desk_every_day"]),
    ]
    if ev["avg_expected"] is not None:
        lines.append(f"{'':<34} expected {ev['avg_expected']:,.0f} per trade vs realised {ev['avg_realised']:,.0f}")
    for k, st in r["by_sessions"].items():
        lines.append(line(f"  entered {k}{'+' if k == '3' else ''} session(s) before expiry", st))
    lines.append("Always the same strategy, every day:")
    for k, st in sorted(r["always"].items(), key=lambda kv: -kv[1].get("total_pnl", 0)):
        lines.append(line("  " + k, st))
    if r["picks"]:
        lines.append("Desk's picks: " + ", ".join(f"{k} {v}" for k, v in r["picks"].items()))
    return "\n".join(lines)
