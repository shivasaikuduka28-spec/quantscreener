"""Price and volume signals for a whole market at once.

Every function takes and returns date x stock frames, so ten years of a few
hundred stocks take seconds. A value on day t uses only data up to t's close.
The same code scores the live universe and runs the historical tests in
research/, so what is tested is what is used.

Signals are oriented so that a higher value is the side published research
expects to do better (for example `low_vol` is minus the volatility).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

YEAR, HALF, QUARTER, MONTH = 250, 126, 63, 21

DESCRIPTIONS = {
    "mom_12_1": "12-month return, skipping the last month",
    "mom_6_1": "6-month return, skipping the last month",
    "mom_3": "3-month return",
    "mom_1": "1-month return",
    "rev_5": "last week's losers (reversal)",
    "mom_risk": "6- and 12-month return per unit of risk (as in NSE's momentum indices)",
    "mom_resid": "12-month return not explained by the market, per unit of risk",
    "high_52w": "closeness to the 52-week high",
    "trend_200": "distance above the 200-day average",
    "trend_50": "distance above the 50-day average",
    "low_vol": "low volatility (60 days)",
    "low_beta": "low beta (250 days)",
    "low_ivol": "low stock-specific volatility (60 days)",
    "no_lottery": "no very large up-day in the last month",
    "turnover_up": "traded value rising against its own year",
    "up_volume": "share of the month's traded value on up days",
    "illiquid": "price impact per rupee traded",
    "small": "small traded value",
    "delivery": "share of volume taken as delivery (20 days)",
    "delivery_up": "delivery share rising against its own half-year",
    "overnight": "return earned overnight (60 days)",
    "intraday": "return earned during the session (60 days)",
    "drift": "direction of the last big, heavy-volume surprise (40 days)",
    "industry_mom": "6-month return of the stock's industry",
}


def _roll(x: pd.DataFrame, n: int, frac: float = 0.8):
    return x.rolling(n, min_periods=max(int(n * frac), 2))


def features(p: dict[str, pd.DataFrame], industry: pd.Series | None = None,
             universe: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """All signals. `p` holds adjusted open, high, low, close and `value`
    (money traded; close x volume when absent), and `delivery` if known.
    `universe` (NaN = not investable that day) defines the market the betas
    and industry averages use; default: every stock."""
    C = p["close"].ffill(limit=5)
    O = p["open"]
    val = p["value"] if "value" in p else p["close"] * p["volume"]
    lr = np.log(C).diff()
    inside = lr if universe is None else lr.where(universe.shift().notna())
    m = inside.clip(-0.2, 0.2).mean(axis=1)  # the equal-weighted market
    v60, v250 = _roll(lr, 60).std(), _roll(lr, YEAR).std()
    f: dict[str, pd.DataFrame] = {}
    lc = np.log(C)
    f["mom_12_1"] = lc.shift(MONTH) - lc.shift(YEAR)
    f["mom_6_1"] = lc.shift(MONTH) - lc.shift(HALF)
    f["mom_3"] = lc - lc.shift(QUARTER)
    f["mom_1"] = lc - lc.shift(MONTH)
    f["rev_5"] = lc.shift(5) - lc
    f["mom_risk"] = (f["mom_12_1"] / np.sqrt(YEAR - MONTH) + f["mom_6_1"] / np.sqrt(HALF - MONTH)) / v250
    # market model, betas known the day before
    mc = m - _roll(m, YEAR).mean()
    cov = _roll(lr.mul(mc, axis=0), YEAR).mean()
    beta = cov.div(_roll(mc * mc, YEAR).mean(), axis=0).clip(-1, 4)
    resid = lr - beta.shift().mul(m, axis=0)
    rs = _roll(resid, YEAR - MONTH)
    f["mom_resid"] = (rs.mean() / rs.std()).shift(MONTH)
    f["high_52w"] = lc - np.log(_roll(C, YEAR).max())
    f["trend_200"] = lc - np.log(_roll(C, 200).mean())
    f["trend_50"] = lc - np.log(_roll(C, 50).mean())
    f["low_vol"], f["low_beta"] = -v60, -beta
    f["low_ivol"] = -_roll(resid, 60).std()
    f["no_lottery"] = -_roll(lr, MONTH).max()
    v20 = _roll(val, 20).mean()
    f["turnover_up"] = np.log(v20.replace(0, np.nan)) - np.log(_roll(val, YEAR).mean().replace(0, np.nan))
    f["up_volume"] = _roll(val.where(lr > 0, 0.0), 20).sum() / _roll(val, 20).sum().replace(0, np.nan)
    f["illiquid"] = np.log(_roll((lr.abs() / val.replace(0, np.nan)), 60, 0.6).mean())
    f["small"] = -np.log(_roll(val, 60).median().replace(0, np.nan))
    if "delivery" in p and p["delivery"].notna().any().any():
        d = p["delivery"]
        f["delivery"] = _roll(d, 20).mean()
        f["delivery_up"] = _roll(d, 10).mean() / _roll(d, HALF).mean() - 1
    f["overnight"] = _roll(np.log(O / C.shift()).clip(-0.2, 0.2), 60).sum()
    f["intraday"] = _roll(np.log(C / O).clip(-0.2, 0.2), 60).sum()
    z = resid / _roll(resid, HALF).std().shift()
    heavy = val / _roll(val, 60).median().shift()
    event = z.where((z.abs() >= 3) & (heavy >= 2)).clip(-6, 6)
    f["drift"] = event.ffill(limit=40).fillna(0.0).where(C.notna())
    if industry is not None:
        x = f["mom_6_1"] if universe is None else f["mom_6_1"].where(universe.notna())
        f["industry_mom"] = group_mean(x, industry)
    return f


def group_mean(x: pd.DataFrame, groups: pd.Series) -> pd.DataFrame:
    """Each stock's group average on each day (NaN for stocks with no group)."""
    g = groups.reindex(x.columns)
    out = pd.DataFrame(np.nan, index=x.index, columns=x.columns)
    for name in g.dropna().unique():
        cols = g.index[g == name]
        out[cols] = np.repeat(x[cols].mean(axis=1).to_numpy()[:, None], len(cols), axis=1)
    return out


def ranks(x: pd.DataFrame, universe: pd.DataFrame | None = None, groups: pd.Series | None = None) -> pd.DataFrame:
    """Cross-sectional percentile rank of each day, from -0.5 (worst) to +0.5.
    With `groups`, the rank is taken after removing each group's average, so
    a whole industry can't fill the top of the list."""
    if universe is not None:
        x = x.where(universe.notna())
    if groups is not None:
        x = x - group_mean(x, groups).fillna(0.0)
    r = x.rank(axis=1, pct=True)
    n = x.notna().sum(axis=1)
    return r.sub(0.5 * (1 + 1 / n.where(n > 0)), axis=0)


def forward_returns(p: dict[str, pd.DataFrame], h: int) -> pd.DataFrame:
    """Return from the next session's open to the close h sessions after the
    signal. A stock that stops trading is sold at its last price."""
    C = p["close"].ffill()
    out = C.shift(-h) / p["open"].shift(-1) - 1
    if h > 0:
        out.iloc[-h:] = np.nan
    return out


def surprises(p: dict[str, pd.DataFrame], beta: pd.DataFrame, universe: pd.DataFrame | None = None) -> dict[str, pd.DataFrame]:
    """The part of each day's move the market doesn't explain (`resid`), its
    usual size (`rvol`, 60 days), the day's traded value against its usual one
    (`heavy`) and falls beyond 3 usual sizes on at least twice the value (`fell`)."""
    lr = np.log(p["close"].ffill()).diff()
    inside = lr if universe is None else lr.where(universe.shift().notna())
    resid = lr - beta.shift().mul(inside.clip(-0.2, 0.2).mean(axis=1), axis=0)
    rvol = _roll(resid, 60).std()
    val = p["value"] if "value" in p else p["close"] * p["volume"]
    heavy = val / _roll(val, 60, 0.6).median().shift()
    return {"resid": resid, "rvol": rvol, "heavy": heavy, "fell": (resid / rvol.shift() <= -3) & (heavy >= 2)}


def results_moves(x: dict[str, pd.DataFrame], days: pd.DataFrame) -> pd.DataFrame:
    """How the market took each company's results: the move beyond the market's
    on the results day and the day after it (results come out during or after
    trading), in usual sizes. Known at the close of that second day, where it
    is written; `days` has a date and a symbol for each results meeting."""
    r, sd = x["resid"].to_numpy(), x["rvol"].to_numpy()
    out = np.full(r.shape, np.nan)
    at = {s: j for j, s in enumerate(x["resid"].columns)}
    idx = x["resid"].index
    for d, s in days[["date", "symbol"]].itertuples(index=False):
        j, t = at.get(s), int(idx.searchsorted(d))
        if j is not None and 1 <= t < len(idx) - 1 and np.isfinite(sd[t - 1, j]) and sd[t - 1, j] > 0:
            out[t + 1, j] = (r[t, j] + r[t + 1, j]) / (sd[t - 1, j] * 2 ** 0.5)
    return pd.DataFrame(out, index=idx, columns=x["resid"].columns)


def rsi(close: pd.DataFrame, n: int = 2) -> pd.DataFrame:
    d = close.diff()
    up, down = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean(), (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 * up / (up + down).replace(0, np.nan)
