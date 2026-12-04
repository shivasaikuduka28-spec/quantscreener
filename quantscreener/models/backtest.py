"""Walk-forward (expanding window) backtests: the only honest way to judge a
market forecaster. Every prediction is made by a model trained strictly on
data before that point, with a purge gap equal to the horizon."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..compute import COMPUTE
from .forecaster import MultiHorizonForecaster


def walk_forward(feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, horizon: int,
                 bars_per_year: float, halflife: int, min_train: int, step: int,
                 cost_bps: float = 2.0, p_threshold: float = 0.55, vol_model: str = "ewma") -> dict:
    preds = []
    n = len(close)
    start = min_train
    while start < n - horizon:
        COMPUTE.service()  # one fold at a time: urgent work can run in between
        end = min(start + step, n - horizon)
        tr_close = close.iloc[: start - horizon]  # purge: targets must be known at `start`
        m = MultiHorizonForecaster([horizon], bars_per_year, halflife, val_frac=0.25, vol_model=vol_model)
        m.fit(feats.loc[tr_close.index], tr_close, vix)
        if horizon not in m.fits:
            start = end
            continue
        fit = m.fits[horizon]
        X = feats.iloc[start:end][m.feature_names].to_numpy(dtype=float)
        mu = fit.alpha * fit.raw_predict(X)
        sh = m.sigma_h(close.iloc[:end], vix, horizon).iloc[start:end].to_numpy()
        p_up = 1 - np.searchsorted(fit.resid, -mu) / len(fit.resid)
        lo = mu + fit.resid_q[0.05]
        hi = mu + fit.resid_q[0.95]
        realised = np.log(close.shift(-horizon) / close).iloc[start:end].to_numpy()
        preds.append(pd.DataFrame({
            "pred_ret": mu * sh, "p_up": p_up, "lo90": lo * sh, "hi90": hi * sh, "realised": realised,
        }, index=close.index[start:end]))
        start = end
    if not preds:
        return {"error": "not enough data"}
    df = pd.concat(preds).dropna()
    return {"horizon": horizon, "vol_model": m.vol_name, **summarize(df, horizon, cost_bps, p_threshold), "_frame": df}


def summarize(df: pd.DataFrame, horizon: int, cost_bps: float, p_threshold: float) -> dict:
    r = df["realised"]
    up = (r > 0).astype(float)
    confident = (df["p_up"] >= p_threshold) | (df["p_up"] <= 1 - p_threshold)
    hit_all = float((np.sign(df["pred_ret"]) == np.sign(r))[df["pred_ret"] != 0].mean()) if (df["pred_ret"] != 0).any() else float("nan")
    hit_conf = float(((df["p_up"] > 0.5) == (r > 0))[confident].mean()) if confident.any() else float("nan")
    coverage = float(((r >= df["lo90"]) & (r <= df["hi90"])).mean())
    # interval score of the 90% band (Gneiting & Raftery): width plus 20x any
    # miss; lower is better, and it rewards bands that are narrow AND honest
    width = df["hi90"] - df["lo90"]
    iscore = width + 20 * (df["lo90"] - r).clip(lower=0) + 20 * (r - df["hi90"]).clip(lower=0)
    brier = float(((df["p_up"] - up) ** 2).mean())
    brier_base = float(((up.mean() - up) ** 2).mean())
    ic = float(df["pred_ret"].corr(r, method="spearman")) if df["pred_ret"].std() > 0 else 0.0
    # Non-overlapping strategy: trade every `horizon` bars, long/short/flat by p_up.
    sub = df.iloc[::horizon]
    pos = np.where(sub["p_up"] >= p_threshold, 1, np.where(sub["p_up"] <= 1 - p_threshold, -1, 0))
    turns = np.abs(np.diff(np.r_[0, pos]))
    strat = pos * sub["realised"].to_numpy() - turns * cost_bps / 1e4
    bh = sub["realised"].to_numpy()
    periods_per_year = None
    if len(sub) > 1:
        span_days = (sub.index[-1] - sub.index[0]).days or 1
        periods_per_year = len(sub) / span_days * 365
    def _sharpe(x):
        return float(np.mean(x) / np.std(x) * np.sqrt(periods_per_year)) if np.std(x) > 0 and periods_per_year else 0.0
    equity = np.exp(np.cumsum(strat))
    dd = float((equity / np.maximum.accumulate(equity) - 1).min()) if len(equity) else 0.0
    return {
        "n_predictions": int(len(df)),
        "direction_hit_rate": hit_all,
        "confident_share": float(confident.mean()),
        "confident_hit_rate": hit_conf,
        "band90_coverage": coverage,
        "band90_width_pct": float(100 * width.mean()), "interval_score_90_pct": float(100 * iscore.mean()),
        "brier": brier, "brier_baseline": brier_base,
        "brier_skill": float(1 - brier / brier_base) if brier_base else 0.0,
        "information_coefficient": ic,
        "strategy_total_return": float(np.exp(strat.sum()) - 1),
        "buy_hold_total_return": float(np.exp(bh.sum()) - 1),
        "strategy_sharpe": _sharpe(strat), "buy_hold_sharpe": _sharpe(bh),
        "strategy_max_drawdown": dd,
        "trades": int((turns > 0).sum()),
        "start": str(df.index[0]), "end": str(df.index[-1]),
    }
