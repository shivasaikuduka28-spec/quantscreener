"""Nifty forecasting service: intraday (5-minute) path for the rest of today,
daily path for the next 10 sessions, and the headline numbers an options
trader needs: today's close, tomorrow's close, expiry-day range."""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime

import numpy as np
import pandas as pd
from scipy.stats import norm

from ..data.base import (IST, MARKET_CLOSE, is_market_open, next_trading_days,
                         now_ist, session_bar_times)
from ..features import daily_features, intraday_features
from ..universe import GLOBAL_CUES, INDIA_VIX, NIFTY_INDEX
from .backtest import walk_forward
from .forecaster import QUANTILES, MultiHorizonForecaster

log = logging.getLogger(__name__)

INTRADAY_H = [1, 3, 6, 12, 24, 48, 75]
DAILY_H = [1, 2, 3, 4, 5, 6, 10, 11]
INTRADAY_BPY = 75 * 250
DAILY_BPY = 250
Z90 = norm.ppf(0.95)
Z50 = norm.ppf(0.75)


def future_bar_times(last: pd.Timestamp, n: int) -> list[pd.Timestamp]:
    out: list[pd.Timestamp] = []
    d = last.date()
    times = [t for t in session_bar_times(d) if t > last]
    while len(out) < n:
        out.extend(times)
        d = next_trading_days(d, 1)[0]
        times = list(session_bar_times(d))
    return out[:n]


def _interp_paths(fc: dict[int, dict], n: int) -> dict[float, np.ndarray]:
    """Interpolate quantile log-returns between horizons in sqrt-time."""
    hs = np.array(sorted(fc))
    out = {}
    steps = np.arange(1, n + 1)
    for q in QUANTILES:
        vals = np.array([fc[h]["ret_q"][q] for h in hs])
        x = np.r_[0.0, np.sqrt(hs)]
        y = np.r_[0.0, vals]
        sx = np.sqrt(steps)
        out[q] = np.where(sx <= x[-1], np.interp(sx, x, y), y[-1] * sx / x[-1])
    return out


def _combine(a: dict[float, float], b: dict[float, float]) -> dict[float, float]:
    """Sum of two independent log-return distributions given as quantiles; the
    medians add and each side's half-width adds in quadrature."""
    med = a[0.5] + b[0.5]
    out = {0.5: med}
    for q in QUANTILES:
        if q == 0.5:
            continue
        out[q] = med + math.copysign(math.hypot(a[q] - a[0.5], b[q] - b[0.5]), q - 0.5)
    return out


def _p_up_from_q(q: dict[float, float]) -> float:
    med = q[0.5]
    hw = (q[0.95] - q[0.05]) / (2 * Z90) or 1e-9
    return float(norm.cdf(med / hw))


class NiftyService:
    def __init__(self, provider, settings):
        self.p = provider
        self.s = settings
        self.intraday_model: MultiHorizonForecaster | None = None
        self.daily_model: MultiHorizonForecaster | None = None
        self.trained_at: dict[str, float] = {}
        self.backtests: dict = {}
        self._lock = threading.Lock()

    # ---------------- data ----------------
    def _daily_inputs(self):
        nifty = self.p.history(NIFTY_INDEX, "1d", "10y")
        vix = self.p.history(INDIA_VIX, "1d", "10y")["close"]
        cues = {}
        if not self.s.synthetic:
            for name in ("S&P 500", "Nasdaq", "Nikkei", "USD/INR", "Brent", "US 10Y"):
                h = self.p.history(GLOBAL_CUES[name], "1d", "10y")
                if not h.empty:
                    cues[name] = h["close"]
        return nifty, vix, cues

    def _intraday_inputs(self):
        bars = self.p.history(NIFTY_INDEX, "5m", "60d")
        vix = self.p.history(INDIA_VIX, "1d", "1y")["close"]
        return bars, vix

    @staticmethod
    def _vix_on_index(vix: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
        """Previous session's VIX close mapped onto an intraday index (no look-ahead)."""
        v = vix.copy()
        v.index = pd.Index([d.date() for d in v.index])
        v = v[~v.index.duplicated(keep="last")].shift(1)
        return pd.Series(pd.Index(idx.date).map(v), index=idx, dtype=float).ffill()

    # ---------------- training ----------------
    def train(self, force: bool = False) -> None:
        with self._lock:
            now = time.time()
            if force or now - self.trained_at.get("daily", 0) > 6 * 3600:
                nifty, vix, cues = self._daily_inputs()
                if len(nifty) > 400:
                    nifty = self._complete_daily(nifty)
                    f = daily_features(nifty, vix, cues)
                    vix_al = self._align_daily(vix, nifty.index)
                    self.daily_model = MultiHorizonForecaster(DAILY_H, DAILY_BPY, 20).fit(f, nifty["close"], vix_al)
                    self.trained_at["daily"] = now
                    log.info("daily model trained on %d rows", len(nifty))
            if force or now - self.trained_at.get("intraday", 0) > 1800:
                bars, vix = self._intraday_inputs()
                if len(bars) > 600:
                    f = intraday_features(bars, vix)
                    v = self._vix_on_index(vix, bars.index)
                    self.intraday_model = MultiHorizonForecaster(INTRADAY_H, INTRADAY_BPY, 36).fit(f, bars["close"], v)
                    self.trained_at["intraday"] = now
                    log.info("intraday model trained on %d bars", len(bars))

    @staticmethod
    def _align_daily(series: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
        s = series.copy()
        s.index = pd.Index([d.date() for d in s.index])
        s = s[~s.index.duplicated(keep="last")]
        return pd.Series(pd.Index(idx.date).map(s), index=idx, dtype=float).ffill()

    @staticmethod
    def _complete_daily(df: pd.DataFrame) -> pd.DataFrame:
        """Drop today's still-forming daily bar while the market is open."""
        if len(df) and is_market_open() and df.index[-1].date() == now_ist().date():
            return df.iloc[:-1]
        return df

    # ---------------- forecasting ----------------
    def forecast(self, news_sentiment: float = 0.0) -> dict:
        if self.daily_model is None or self.intraday_model is None:
            self.train()
        now = now_ist()
        # Sentiment overlay: |s|<=1 shifts the 1-day median by at most 0.15 sigma.
        # This is a deliberately small, hand-set prior until enough logged
        # sentiment history exists to fit it (see storage.prediction_log).
        news_shift = 0.15 * float(np.clip(news_sentiment, -1, 1))
        out: dict = {"generated_at": now.isoformat(), "market_open": is_market_open(now),
                     "data_source": self.p.name, "news_shift_sigma": news_shift}

        bars, vix = self._intraday_inputs()
        spot = float(bars["close"].iloc[-1]) if len(bars) else None
        out["spot"] = spot
        out["last_bar"] = bars.index[-1].isoformat() if len(bars) else None

        # ---- intraday path -----
        intraday_fc = None
        if self.intraday_model and self.intraday_model.fits and len(bars):
            f = intraday_features(bars, vix)
            v = self._vix_on_index(vix, bars.index)
            intraday_fc = self.intraday_model.predict_last(f, bars["close"], v, news_shift / 2)
            n = 75
            paths = _interp_paths(intraday_fc, n)
            times = future_bar_times(bars.index[-1], n)
            out["intraday"] = {
                "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close}
                            for ts, r in bars.tail(75 * 3).iterrows()],
                "path": [{"t": int(ts.timestamp()), **{f"q{int(q*100):02d}": float(spot * np.exp(paths[q][i])) for q in QUANTILES}}
                         for i, ts in enumerate(times)],
                "horizons": {str(h): self._fmt(d, spot) for h, d in intraday_fc.items()},
                "skill": self.intraday_model.skill_summary(),
            }

        # ---- daily path -----
        nifty, dvix, cues = self._daily_inputs()
        complete = self._complete_daily(nifty)
        if self.daily_model and self.daily_model.fits and len(complete):
            f = daily_features(complete, dvix, cues)
            vix_al = self._align_daily(dvix, complete.index)
            dfc = self.daily_model.predict_last(f, complete["close"], vix_al, news_shift)
            base_close = float(complete["close"].iloc[-1])
            base_date = complete.index[-1].date()
            open_today = out["market_open"]
            days = next_trading_days(base_date, 10)
            daily_points = []
            today_q = None
            if open_today and intraday_fc and spot:
                # anchor on the intraday model's view of today's close
                bars_left = max(1, len([t for t in session_bar_times(now.date()) if t > bars.index[-1]]))
                ip = _interp_paths(intraday_fc, bars_left)
                today_q = {q: float(np.log(spot / base_close) + ip[q][-1]) for q in QUANTILES}
            # P(up) is quoted against the live spot (what a trader compares with now)
            to_spot = math.log((spot or base_close) / base_close)
            for k, d in enumerate(days, start=1):
                if today_q is not None:
                    if k == 1:
                        q = today_q
                    else:
                        inc = self._increment(dfc, 1, k)
                        q = _combine(today_q, inc)
                else:
                    q = self._ret_q_at(dfc, k)
                daily_points.append({
                    "date": d.isoformat(),
                    "t": int(datetime.combine(d, MARKET_CLOSE, IST).timestamp()),
                    **{f"q{int(qq*100):02d}": float(base_close * np.exp(q[qq])) for qq in QUANTILES},
                    "p_up": _p_up_from_q({qq: v - to_spot for qq, v in q.items()}),
                    "label": "today" if (open_today and k == 1) else None,
                })
            out["daily"] = {
                "base_date": base_date.isoformat(), "base_close": base_close,
                "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close}
                            for ts, r in nifty.tail(180).iterrows()],
                "path": daily_points,
                "skill": self.daily_model.skill_summary(),
            }
            out["headline"] = self._headline(daily_points, open_today, spot or base_close)
        return out

    def _ret_q_at(self, dfc: dict, k: int) -> dict[float, float]:
        if k in dfc:
            return dict(dfc[k]["ret_q"])
        hs = sorted(dfc)
        lo = max([h for h in hs if h <= k], default=hs[0])
        hi = min([h for h in hs if h >= k], default=hs[-1])
        if lo == hi:
            scale = math.sqrt(k / lo)
            return {q: v * scale for q, v in dfc[lo]["ret_q"].items()}
        w = (math.sqrt(k) - math.sqrt(lo)) / (math.sqrt(hi) - math.sqrt(lo))
        return {q: (1 - w) * dfc[lo]["ret_q"][q] + w * dfc[hi]["ret_q"][q] for q in QUANTILES}

    def _increment(self, dfc: dict, a: int, b: int) -> dict[float, float]:
        """Distribution of the return from day a to day b (b > a)."""
        qa, qb = self._ret_q_at(dfc, a), self._ret_q_at(dfc, b)
        med = qb[0.5] - qa[0.5]
        out = {0.5: med}
        for q in QUANTILES:
            if q != 0.5:
                wa, wb = qa[q] - qa[0.5], qb[q] - qb[0.5]
                out[q] = med + math.copysign(math.sqrt(max(wb * wb - wa * wa, 0.25 * wb * wb)), q - 0.5)
        return out

    @staticmethod
    def _fmt(d: dict, spot: float) -> dict:
        return {"p_up": d["p_up"], "median": d["q"][0.5], "low90": d["q"][0.05], "high90": d["q"][0.95],
                "low50": d["q"][0.25], "high50": d["q"][0.75],
                "median_change_pct": 100 * (d["q"][0.5] / spot - 1), "shrink": d["metrics"].get("shrink")}

    @staticmethod
    def _headline(points: list[dict], open_today: bool, spot: float) -> dict:
        def row(p, name):
            return {"name": name, "date": p["date"], "median": p["q50"], "low90": p["q05"], "high90": p["q95"],
                    "low50": p["q25"], "high50": p["q75"], "p_up": p["p_up"],
                    "median_change_pct": 100 * (p["q50"] / spot - 1)}
        h = []
        if open_today:
            h.append(row(points[0], "Today close"))
            h.append(row(points[1], "Tomorrow close"))
            h.append(row(points[min(5, len(points) - 1)], "Next week"))
        else:
            h.append(row(points[0], "Next session close"))
            h.append(row(points[1], "Session after"))
            h.append(row(points[min(4, len(points) - 1)], "Next week"))
        return {"rows": h}

    # ---------------- backtests ----------------
    def run_backtests(self) -> dict:
        res = {}
        nifty, vix, cues = self._daily_inputs()
        nifty = self._complete_daily(nifty)
        if len(nifty) > 600:
            f = daily_features(nifty, vix, cues)
            v = self._align_daily(vix, nifty.index)
            for h in (1, 2, 5):
                r = walk_forward(f, nifty["close"], v, h, DAILY_BPY, 20, min_train=500, step=63)
                r.pop("_frame", None)
                res[f"daily_h{h}"] = r
        bars, dvix = self._intraday_inputs()
        if len(bars) > 1500:
            f = intraday_features(bars, dvix)
            v = self._vix_on_index(dvix, bars.index)
            for h in (12, 75):
                r = walk_forward(f, bars["close"], v, h, INTRADAY_BPY, 36, min_train=900, step=375)
                r.pop("_frame", None)
                res[f"intraday_h{h}"] = r
        self.backtests = {"generated_at": now_ist().isoformat(), "results": res}
        return self.backtests
