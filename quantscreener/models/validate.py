"""Walk-forward validation on REAL market history that ships with the `arch`
package: daily S&P 500 and NASDAQ Composite prices, 1999-2018 (dot-com bust,
2008, 2011, 2015-16, late 2018). Works offline, so anyone can reproduce the
numbers in the README:

    python -m quantscreener validate

Each prediction comes from a model trained only on earlier data (expanding
window, purged), with the same features and code the live daily model uses.

`validate --live` runs the same comparison on each market's own index (Nifty
50, S&P 500) downloaded from Yahoo, with exactly the live model's inputs: ten
years of daily bars, the volatility index and the overnight cues. It also
tests the intraday model on the last 60 days of 5-minute bars.
"""
from __future__ import annotations

import time

import pandas as pd

from ..features import daily_features
from .backtest import walk_forward, walk_forward_to_close

KEYS = ("band90_coverage", "band90_width_pct", "interval_score_90_pct", "brier_skill", "brier_skill_vs_coin",
        "up_rate", "direction_hit_rate", "n_predictions", "start", "end",
        "hit_rate_from_open", "confident_hit_rate_from_open", "hit_rate_gap", "avg_trade_pct", "t_trade", "trades",
        "strategy_total_return", "strategy_sharpe", "buy_hold_total_return")


def load(name: str) -> pd.DataFrame:
    from arch.data import nasdaq, sp500
    raw = {"sp500": sp500, "nasdaq": nasdaq}[name].load()
    return raw.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].astype(float)


def run(datasets=("sp500", "nasdaq"), horizons=(1, 2, 5), vol_models=("ewma", "garch"),
        min_train: int = 1500, step: int = 63, log=print) -> list[dict]:
    rows = []
    for name in datasets:
        df = load(name)
        f = daily_features(df)
        for h in horizons:
            for vm in vol_models:
                t = time.time()
                r = walk_forward(f, df["close"], None, h, 252, 20, min_train=min_train, step=step, vol_model=vm)
                r.pop("_frame", None)
                row = {"data": name, "h": h, "vol_model": vm, **{k: r.get(k) for k in KEYS},
                       "seconds": round(time.time() - t, 1)}
                rows.append(row)
                if log:
                    log(f"{name:<7} h={h} {vm:<6} coverage {row['band90_coverage']:.3f}  width {row['band90_width_pct']:.2f}%"
                        f"  interval score {row['interval_score_90_pct']:.3f}%  Brier skill {row['brier_skill']:+.4f}"
                        f"  ({row['n_predictions']} forecasts, {row['seconds']}s)")
    return rows


def _garch_line(name: str, close: pd.Series, bpy: float) -> str:
    """The GJR-GARCH fit on the whole series, for the record."""
    from .forecaster import GarchVol
    g = GarchVol(bpy, 20, 11).fit(close)
    if g.params is None:
        return f"{name}: GJR-GARCH not used on the full history (EWMA instead)"
    p = g.params
    return (f"{name}: GJR-GARCH alpha {p['alpha[1]']:.3f} gamma {p['gamma[1]']:.3f} beta {p['beta[1]']:.3f} "
            f"nu {p['nu']:.1f} persistence {g.persistence:.4f} ({len(close)} days)")


def _fmt(row: dict) -> str:
    if not row.get("n_predictions"):
        return f"{row['data']:<10} h={row['h']:<5} {row['vol_model']:<11} no forecasts (not enough history)"
    el = row.get("early_late")
    extra = f"  coverage early/late in the session {el[0]:.3f}/{el[1]:.3f}" if el and None not in el else ""
    late = ""
    if row.get("hit_rate_from_open") is not None:  # what was left once it could be traded
        t = f", {row['avg_trade_pct']:+.3f}% a trade after costs (t {row['t_trade']:+.1f})" if row.get("t_trade") is not None else ""
        late = (f"  from the open {row['hit_rate_from_open']:.3f} (when confident {row['confident_hit_rate_from_open']:.3f}, the gap itself {row['hit_rate_gap']:.3f}); "
                f"traded from the open {100 * row['strategy_total_return']:+.1f}% in {row['trades']} trades{t}")
    return (f"{row['data']:<10} h={row['h']:<5} {row['vol_model']:<11} coverage {row['band90_coverage']:.3f}{extra}  "
            f"width {row['band90_width_pct']:.2f}%  interval score {row['interval_score_90_pct']:.3f}%  "
            f"Brier skill {row['brier_skill']:+.4f} (vs coin flip {row['brier_skill_vs_coin']:+.4f}, "
            f"up {100 * row['up_rate']:.0f}% of the time)  hit rate {row['direction_hit_rate']:.3f}{late}  "
            f"({row['n_predictions']} forecasts {row['start']} to {row['end']}, {row['seconds']}s)")


INTRADAY_VOL = ("ewma", "session:1")


def run_live(markets=None, horizons=(1, 2, 5), vol_models=("ewma", "garch"), log=print,
             intraday_vol=INTRADAY_VOL) -> list[dict]:
    """Walk-forward test on live index history; needs internet (Yahoo)."""
    from ..engine import Engine

    eng = Engine(markets=markets)
    rows = []
    for mid, d in eng.desks.items():
        svc = d.index
        name = {"IN": "Nifty 50", "US": "S&P 500"}.get(mid, svc.m.index_name)
        idx, vix, cues = svc._daily_inputs()
        idx = svc._complete_daily(idx)
        if len(idx) < 600:
            if log:
                log(f"{name}: only {len(idx)} daily bars from the data source; skipped")
            continue
        f = daily_features(idx, vix, cues, svc.cutoffs(idx.index))
        v = svc._align_daily(vix, idx.index)
        if log:
            log(_garch_line(name, idx["close"], svc.daily_bpy))
        for h in horizons:
            for vm in vol_models:
                t = time.time()
                r = walk_forward(f, idx["close"], v, h, svc.daily_bpy, 20, min_train=500, step=63, vol_model=vm, open_=idx["open"])
                r.pop("_frame", None)
                row = {"data": name, "h": h, "vol_model": vm, **{k: r.get(k) for k in KEYS},
                       "seconds": round(time.time() - t, 1)}
                rows.append(row)
                if log:
                    log(_fmt(row))
        bars, dvix = svc._intraday_inputs()
        if len(bars) <= 1500:
            if log:
                log(f"{name} 5-minute: only {len(bars)} bars from the data source; skipped")
            continue
        f = svc._ifeat(bars, dvix)
        v = svc._vix_on_index(dvix, bars.index)
        for vm in intraday_vol:
            for h in (12, svc.session_bars, "close"):
                t = time.time()
                if h == "close":  # the "today close" forecast shown while the market is open
                    r = walk_forward_to_close(f, bars["close"], v, svc.intraday_h, svc.intraday_bpy, 36,
                                              min_train=900, step=5 * svc.session_bars, vol_model=vm)
                else:
                    r = walk_forward(f, bars["close"], v, h, svc.intraday_bpy, 36, min_train=900,
                                     step=5 * svc.session_bars, vol_model=vm)
                r.pop("_frame", None)
                row = {"data": f"{name} 5m", "h": h, "vol_model": vm, **{k: r.get(k) for k in KEYS},
                       "seconds": round(time.time() - t, 1)}
                if h == "close":
                    row["early_late"] = (r.get("coverage_early_session"), r.get("coverage_late_session"))
                rows.append(row)
                if log:
                    log(_fmt(row))
    return rows
