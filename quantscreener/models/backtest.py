"""Walk-forward (expanding window) backtests: the only honest way to judge a
market forecaster. Every prediction is made by a model trained strictly on
data before that point, with a purge gap equal to the horizon."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..compute import COMPUTE
from scipy.stats import norm

from .forecaster import QUANTILES, MultiHorizonForecaster, add_returns, later_days


def walk_forward(feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, horizon: int,
                 bars_per_year: float, halflife: int, min_train: int, step: int,
                 cost_bps: float = 2.0, p_threshold: float = 0.55, vol_model: str = "ewma",
                 open_: pd.Series | None = None) -> dict:
    """`open_`: the bars' opens, for the daily forecasts. They use what is known
    up to the next bar's open (the US session ends in between), so they count
    from the last close but can only be traded from that open: the trading
    result is measured from there. And they are built as the app shows them: the
    next session's view, carried on to later ones."""
    preds = []
    n = len(close)
    start = min_train
    hs = [horizon] if open_ is None else sorted({1, horizon})
    while start < n - horizon:
        COMPUTE.service()  # one fold at a time: urgent work can run in between
        end = min(start + step, n - horizon)
        tr_close = close.iloc[: start - horizon]  # purge: targets must be known at `start`
        m = MultiHorizonForecaster(hs, bars_per_year, halflife, val_frac=0.25, vol_model=vol_model)
        m.fit(feats.loc[tr_close.index], tr_close, vix)
        if any(h not in m.fits for h in hs):
            start = end
            continue
        fit = m.fits[hs[0]]
        X = feats.iloc[start:end][m.feature_names].to_numpy(dtype=float)
        mu = fit.alpha * fit.raw_predict(X)
        realised = np.log(close.shift(-horizon) / close).iloc[start:end].to_numpy()
        if open_ is None:
            sh = m.sigma_h(close.iloc[:end], vix, horizon).iloc[start:end].to_numpy()
            row = {"pred_ret": mu * sh, "p_up": 1 - np.searchsorted(fit.resid, -mu) / len(fit.resid),
                   "lo90": (mu + fit.resid_q[0.05]) * sh, "hi90": (mu + fit.resid_q[0.95]) * sh, "realised": realised}
        else:
            flat = {h: {q: x.iloc[start:end].to_numpy() for q, x in m.flat(close.iloc[:end], vix, h).items()} for h in hs}
            view = mu * m.sigma_h(close.iloc[:end], vix, 1).iloc[start:end].to_numpy()
            z = {q: x + view for q, x in flat[1].items()}
            if horizon > 1:
                z = add_returns(z, later_days(flat[1], flat[horizon]))
            row = {"pred_ret": z[0.5], "p_up": norm.cdf(z[0.5] * 2 * norm.ppf(0.95) / (z[0.95] - z[0.05])),
                   "lo90": z[0.05], "hi90": z[0.95], "realised": realised,
                   "from_open": np.log(close.shift(-horizon) / open_.shift(-1)).iloc[start:end].to_numpy()}
        preds.append(pd.DataFrame(row, index=close.index[start:end]))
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
    # The usual reference is the test period's own up-rate, which is hindsight:
    # in a short window that trended (six weeks of 5-minute bars) it beats any
    # honest forecast. A coin flip is the reference known in advance.
    brier_base = float(((up.mean() - up) ** 2).mean())
    ic = float(df["pred_ret"].corr(r, method="spearman")) if df["pred_ret"].std() > 0 else 0.0
    # Non-overlapping strategy: trade every `horizon` bars, long/short/flat by p_up.
    sub = df.iloc[::horizon]
    pos = np.where(sub["p_up"] >= p_threshold, 1, np.where(sub["p_up"] <= 1 - p_threshold, -1, 0))
    later = "from_open" in df  # traded from the next open: in then, out at the target close, costs both ways
    turns = 2 * np.abs(pos) if later else np.abs(np.diff(np.r_[0, pos]))
    strat = pos * sub["from_open" if later else "realised"].to_numpy() - turns * cost_bps / 1e4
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
        # forecasts from every bar overlap: what counts is how many outcomes share nothing with each other
        "n_separate": int(len(sub)), "n_separate_confident": int((pos != 0).sum()),
        "direction_hit_rate": hit_all,
        "confident_share": float(confident.mean()),
        "confident_hit_rate": hit_conf,
        "band90_coverage": coverage,
        "band90_width_pct": float(100 * width.mean()), "interval_score_90_pct": float(100 * iscore.mean()),
        "brier": brier, "brier_baseline": brier_base,
        "brier_skill": float(1 - brier / brier_base) if brier_base else 0.0,
        "brier_skill_vs_coin": float(1 - brier / 0.25), "up_rate": float(up.mean()),
        "information_coefficient": ic,
        "strategy_total_return": float(np.exp(strat.sum()) - 1),
        "buy_hold_total_return": float(np.exp(bh.sum()) - 1),
        "strategy_sharpe": _sharpe(strat), "buy_hold_sharpe": _sharpe(bh),
        "strategy_max_drawdown": dd,
        "trades": int((turns > 0).sum()),
        **(_after_open(df, pos, strat, confident) if later else {}),
        "start": str(df.index[0]), "end": str(df.index[-1]),
    }


def _after_open(df: pd.DataFrame, pos: np.ndarray, strat: np.ndarray, confident: pd.Series) -> dict:
    """How much of the forecast was still to come at the open it could first be traded at."""
    call, left = np.sign(df["pred_ret"]), df["from_open"]
    gap = df["realised"] - left  # last close to the open, already in the price
    moved = (call != 0) & (left != 0)
    right = lambda x, w: float((call == np.sign(x))[w].mean()) if w.any() else float("nan")
    traded = strat[pos != 0]
    sd = float(np.std(traded, ddof=1)) if len(traded) > 2 else 0.0
    return {"traded_from": "the next open", "hit_rate_from_open": right(left, moved),
            "confident_hit_rate_from_open": right(left, moved & confident),
            "hit_rate_gap": right(gap, (call != 0) & (gap.abs() > 1e-9)),
            "avg_trade_pct": float(100 * traded.mean()) if len(traded) else None,
            "t_trade": float(traded.mean() / sd * np.sqrt(len(traded))) if sd > 0 else None}


def walk_forward_to_close(feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, horizons: list[int],
                          bars_per_year: float, halflife: int, min_train: int, step: int,
                          vol_model: str = "ewma", p_threshold: float = 0.55) -> dict:
    """Walk-forward test of the "today's close" forecast the dashboard shows
    while the market is open: from every bar, the return to that session's
    last bar, read off the model's path exactly as the live forecast does.
    Only sessions with a full set of bars count."""
    idx = pd.DatetimeIndex(close.index)
    dates = pd.Series(idx.date)
    counts = dates.map(dates.value_counts())
    full = (counts == counts.mode().iloc[0]).to_numpy()
    pos = np.arange(len(close))
    last = dates.groupby(dates).transform(lambda g: g.index.max()).to_numpy()
    left = last - pos
    target = np.log(close.to_numpy()[last] / close.to_numpy())
    preds = []
    n, H = len(close), max(horizons)
    start = min_train
    while start < n:
        COMPUTE.service()
        end = min(start + step, n)
        tr_close = close.iloc[: start - H]
        m = MultiHorizonForecaster(horizons, bars_per_year, halflife, val_frac=0.25, vol_model=vol_model)
        m.fit(feats.loc[tr_close.index], tr_close, vix)
        rows = np.array([i for i in range(start, end) if full[i] and left[i] >= 1], dtype=int)
        if m.fits and len(rows):
            q = m.quantiles_at(feats, close.iloc[:end], vix, rows, left[rows])
            hw = (q[0.95] - q[0.05]) / (2 * norm.ppf(0.95))
            preds.append(pd.DataFrame({
                "pred_ret": q[0.5], "p_up": norm.cdf(q[0.5] / np.maximum(hw, 1e-9)),
                "lo90": q[0.05], "hi90": q[0.95], "realised": target[rows], "bars_left": left[rows],
            }, index=close.index[rows]))
        start = end
    if not preds:
        return {"error": "not enough data"}
    df = pd.concat(preds).dropna()
    out = summarize(df, 1, 0.0, p_threshold)
    for k in ("strategy_total_return", "buy_hold_total_return", "strategy_sharpe", "buy_hold_sharpe",
              "strategy_max_drawdown", "trades"):
        out.pop(k, None)  # overlapping targets: a per-bar trading backtest would double count
    day = pd.DatetimeIndex(df.index).date  # every forecast of a session shares its close
    sure = ((df["p_up"] >= p_threshold) | (df["p_up"] <= 1 - p_threshold)).to_numpy()
    out.update(n_separate=len(set(day)), n_separate_confident=len(set(day[sure])))
    early = df["bars_left"] > df["bars_left"].median()
    cov = (df["realised"] >= df["lo90"]) & (df["realised"] <= df["hi90"])
    return {"horizon": "close", "vol_model": m.vol_name, **out,
            "coverage_early_session": float(cov[early].mean()), "coverage_late_session": float(cov[~early].mean()),
            "_frame": df}


def walk_forward_quantiles(feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, horizons: list[int],
                           bars_per_year: float, halflife: int, rows: list[int], refit_every: int = 21,
                           vol_model: str = "ewma", min_train: int = 500,
                           conformal: bool = True) -> dict[int, dict[int, dict[float, float]]]:
    """Out-of-sample forecast quantiles (log-returns) for each row in `rows` and
    each horizon. A model is trained on what was known at the close of the first
    row of each block (targets that end later are unknown, so they drop out)
    and serves the next `refit_every` rows. Returns {row: {h: {q: log-return}}}."""
    rows = sorted(r for r in rows if r >= min_train)
    out: dict[int, dict[int, dict[float, float]]] = {}
    for i in range(0, len(rows), refit_every):
        COMPUTE.service()
        block = rows[i: i + refit_every]
        known = close.iloc[: block[0] + 1]
        m = MultiHorizonForecaster(horizons, bars_per_year, halflife, val_frac=0.25, vol_model=vol_model,
                                   conformal=conformal)
        m.fit(feats.loc[known.index], known, vix)
        if not m.fits:
            continue
        X = feats.iloc[block][m.feature_names].to_numpy(dtype=float)
        hs, z = m._z(X)
        upto = close.iloc[: block[-1] + 1]  # each bar's sigma uses data up to that bar
        sig = {h: m.sigma_h(upto, vix, int(h)).to_numpy()[block] for h in hs}
        for j, r in enumerate(block):
            out[r] = {int(h): {q: float(z[q][j, k] * sig[h][j]) for q in QUANTILES} for k, h in enumerate(hs)}
    return out
