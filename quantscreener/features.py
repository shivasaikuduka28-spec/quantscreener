"""Feature engineering. Every feature at time t uses only data available at t
(no look-ahead); targets are built separately with forward shifts."""
from __future__ import annotations

import numpy as np
import pandas as pd


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).fillna(50)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    pc = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def macd_hist(close: pd.Series) -> pd.Series:
    m = close.ewm(span=12, adjust=False).mean() - close.ewm(span=26, adjust=False).mean()
    return m - m.ewm(span=9, adjust=False).mean()


def _common(df: pd.DataFrame, lags: list[int], vol_windows: list[int]) -> pd.DataFrame:
    c = df["close"]
    lr = np.log(c).diff()
    f = pd.DataFrame(index=df.index)
    for k in lags:
        f[f"ret_{k}"] = np.log(c / c.shift(k))
    for w in vol_windows:
        f[f"vol_{w}"] = lr.rolling(w).std()
    a = atr(df)
    f["atr_pct"] = a / c
    f["rsi"] = rsi(c) / 100 - 0.5
    f["macd"] = macd_hist(c) / a
    for span in (20, 50):
        f[f"ema{span}_dist"] = (c - c.ewm(span=span, adjust=False).mean()) / a
    mid = c.rolling(20).mean()
    sd = c.rolling(20).std()
    f["bb_pctb"] = (c - mid) / (2 * sd)
    hi, lo = df["high"].rolling(20).max(), df["low"].rolling(20).min()
    f["range_pos"] = (c - lo) / (hi - lo).replace(0, np.nan) - 0.5
    if df["volume"].sum() > 0:
        f["vol_z"] = np.log1p(df["volume"]) - np.log1p(df["volume"]).rolling(20).mean()
    return f


def intraday_features(df5: pd.DataFrame, vix_daily: pd.Series | None = None, open_minute: int = 9 * 60 + 15,
                      session_minutes: int = 375) -> pd.DataFrame:
    """5-minute bar features. df5 must be indexed in exchange time; the session
    defaults are NSE's (09:15, 375 minutes), pass the calendar's for other markets."""
    bars = max(session_minutes // 5, 1)
    f = _common(df5, lags=[1, 3, 6, 12, 24, bars], vol_windows=[12, bars])
    idx = df5.index
    day = pd.Series(idx.date, index=idx)
    minutes = idx.hour * 60 + idx.minute - open_minute
    f["tod"] = minutes / float(session_minutes)
    f["tod_sin"] = np.sin(np.pi * f["tod"])
    c = df5["close"]
    first_open = df5.groupby(day)["open"].transform("first")
    prev_close = df5.groupby(day)["close"].last().shift()
    pc = day.map(prev_close)
    f["session_ret"] = np.log(c / first_open)
    f["gap"] = np.log(first_open / pc)
    tp = (df5["high"] + df5["low"] + c) / 3
    vol = df5["volume"].replace(0, 1.0)
    cum_pv = (tp * vol).groupby(day).cumsum()
    cum_v = vol.groupby(day).cumsum()
    f["vwap_dist"] = (c - cum_pv / cum_v) / atr(df5)
    sh, sl = df5["high"].groupby(day).cummax(), df5["low"].groupby(day).cummin()
    f["day_range_pos"] = (c - sl) / (sh - sl).replace(0, np.nan) - 0.5
    if vix_daily is not None and len(vix_daily):
        v = vix_daily.copy()
        v.index = pd.Index([d.date() for d in v.index])
        v = v[~v.index.duplicated(keep="last")]
        v_prev = v.shift(1)  # yesterday's close is known all day
        f["vix"] = day.map(v_prev) / 100
        f["vix_chg"] = day.map(np.log(v_prev / v_prev.shift(1)))
    return f.replace([np.inf, -np.inf], np.nan)


def cue_known_at(close: pd.Series, symbol: str) -> pd.Series:
    """Re-index a cue's daily closes by the moment each close is known (UTC).
    `close` must keep the cue exchange's own time zone (bars at local midnight)."""
    from .universe import CUE_CLOSE

    hh, mm = (int(x) for x in CUE_CLOSE.get(symbol, "23:59").split(":"))
    idx = pd.DatetimeIndex(close.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    out = close.astype(float).copy()
    out.index = (idx.normalize() + pd.Timedelta(hours=hh, minutes=mm)).tz_convert("UTC")
    out = out.dropna()
    return out[~out.index.duplicated(keep="last")].sort_index()


def _levels_asof(levels: pd.Series, at) -> np.ndarray:
    """The last value of `levels` (indexed by the UTC time it became known) known at each time in `at`."""
    at = pd.DatetimeIndex(at)
    at = (at.tz_localize("UTC") if at.tz is None else at.tz_convert("UTC")).as_unit("ns")
    right = pd.DataFrame({"t": pd.DatetimeIndex(levels.index).tz_convert("UTC").as_unit("ns"),
                          "v": levels.to_numpy(dtype=float)}).sort_values("t")
    order = np.argsort(at.asi8, kind="stable")
    left = pd.DataFrame({"t": at[order]})
    vals = pd.merge_asof(left, right, on="t", direction="backward")["v"].to_numpy()
    out = np.empty(len(at))
    out[order] = vals
    return out


def daily_features(df: pd.DataFrame, vix: pd.Series | None = None, cues: dict[str, pd.Series] | None = None,
                   cutoffs=None) -> pd.DataFrame:
    """Daily features for each bar. Cues are overseas closes indexed by the UTC
    time they became known (cue_known_at); row T uses the cue moves known by
    cutoffs[T], the next session's open, so a forecast made before that open
    could have used them. Without cutoffs, only moves known before the start
    of day T count (strict, no look-ahead)."""
    f = _common(df, lags=[1, 2, 5, 10, 20, 60], vol_windows=[5, 20, 60])
    c = df["close"]
    f["gap"] = np.log(df["open"] / c.shift())
    f["intraday_ret"] = np.log(c / df["open"])
    f["dow"] = df.index.day_of_week / 4.0 - 0.5
    f["sma200_dist"] = np.log(c / c.rolling(200).mean())
    f["drawdown_252"] = np.log(c / c.rolling(252).max())
    d_index = pd.Index([d.date() for d in df.index])
    if vix is not None and len(vix):
        v = vix.copy()
        v.index = pd.Index([d.date() for d in v.index])
        v = v[~v.index.duplicated(keep="last")].reindex(d_index).ffill()
        f["vix"] = v.to_numpy() / 100
        f["vix_chg_1"] = np.log(v / v.shift(1)).to_numpy()
        f["vix_chg_5"] = np.log(v / v.shift(5)).to_numpy()
        # variance risk premium proxy: implied minus realised
        f["vrp"] = f["vix"] - f["vol_20"] * np.sqrt(252)
    at = pd.DatetimeIndex(df.index) if cutoffs is None else pd.DatetimeIndex(cutoffs)
    for name, s in (cues or {}).items():
        if s is None or s.empty:
            continue
        key = "cue_" + "".join(ch for ch in name.lower() if ch.isalnum())
        # The cue's move between the previous row's cutoff and this row's: e.g.
        # the US session that ends before India opens, but not the Nikkei
        # session that closes two hours into it. Live, a cue session still in
        # progress counts with its latest price.
        lv = _levels_asof(s, at)
        lv = np.log(np.where(lv > 0, lv, np.nan))  # crude oil traded below zero in April 2020
        f[key] = np.r_[np.nan, np.diff(lv)] if len(lv) else lv
    return f.replace([np.inf, -np.inf], np.nan)


def forward_log_return(close: pd.Series, h: int) -> pd.Series:
    return np.log(close.shift(-h) / close)
