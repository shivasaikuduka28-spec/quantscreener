"""Index forecasting service, one instance per market (Nifty 50 on NSE, S&P 500
on NYSE): intraday (5-minute) path for the rest of today and the next session,
daily path for the next 10 sessions, and the headline numbers a trader needs:
today's close, tomorrow's close, next week. All times are exchange times."""
from __future__ import annotations

import logging
import math
import threading
import time
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
from scipy.stats import norm

from ..data.base import Calendar, to_tz
from ..features import cue_known_at, daily_features, intraday_features
from .backtest import walk_forward, walk_forward_to_close
from .gap import WORTH, GapModel, gaps, score, walk_forward_gap
from .forecaster import QUANTILES, MultiHorizonForecaster, add_returns, later_days

log = logging.getLogger(__name__)

DAILY_H = [1, 2, 3, 4, 5, 6, 10, 11]
Z90 = norm.ppf(0.95)
Z50 = norm.ppf(0.75)


def intraday_horizons(session_bars: int) -> list[int]:
    """1 bar to one full session ahead (75 bars on NSE, 78 on NYSE)."""
    return [1, 3, 6, 12, 24, 48, session_bars]


def future_bar_times(last: pd.Timestamp, n: int, cal: Calendar) -> list[pd.Timestamp]:
    out: list[pd.Timestamp] = []
    d = last.date()
    times = [t for t in cal.session_bar_times(d) if t > last]
    while len(out) < n:
        out.extend(times)
        d = cal.next_trading_days(d, 1)[0]
        times = list(cal.session_bar_times(d))
    return out[:n]


def _p_up_from_q(q: dict[float, float]) -> float:
    med = q[0.5]
    hw = (q[0.95] - q[0.05]) / (2 * Z90) or 1e-9
    return float(norm.cdf(med / hw))


class IndexService:
    def __init__(self, provider, settings, market):
        self.p = provider
        self.s = settings
        self.m = market
        self.cal: Calendar = market.cal
        self.session_bars = self.cal.bars_per_session(5)
        self.intraday_h = intraday_horizons(self.session_bars)
        self.daily_bpy = market.days_per_year
        self.intraday_bpy = self.session_bars * market.days_per_year
        self.intraday_model: MultiHorizonForecaster | None = None
        self.daily_model: MultiHorizonForecaster | None = None
        self.gap_model: GapModel | None = None
        self.trained_at: dict[str, float] = {}
        self.backtests: dict = {}
        self._lock = threading.Lock()

    # ---------------- data ----------------
    def _hist(self, sym: str, interval: str, period: str) -> pd.DataFrame:
        return to_tz(self.p.history(sym, interval, period), self.cal.tz)

    def _daily_inputs(self):
        idx = self._hist(self.m.index_symbol, "1d", "10y")
        vix = self._hist(self.m.vix_symbol, "1d", "10y")["close"]
        cues = {}
        if not self.s.synthetic:
            for name in self.m.feature_cues:
                sym = self.m.global_cues[name]
                h = self.p.history(sym, "1d", "10y")  # keep the cue exchange's own time zone
                if not h.empty:
                    cues[name] = cue_known_at(h["close"], sym)
        return idx, vix, cues

    def cutoffs(self, index: pd.DatetimeIndex) -> list:
        """For each daily row, the next session's open: the cue information a
        forecast for that row may use must be known by then."""
        out, memo = [], {}
        for d in pd.DatetimeIndex(index).date:
            if d not in memo:
                nd = self.cal.next_trading_days(d, 1)[0]
                memo[d] = pd.Timestamp(datetime.combine(nd, self.cal.open, self.cal.tz))
            out.append(memo[d])
        return out

    def _intraday_inputs(self):
        bars = self._hist(self.m.index_symbol, "5m", "60d")
        vix = self._hist(self.m.vix_symbol, "1d", "1y")["close"]
        return self.to_official_close(bars, self._hist(self.m.index_symbol, "1d", "1y")["close"]), vix

    def to_official_close(self, bars: pd.DataFrame, close: pd.Series) -> pd.DataFrame:
        """5-minute bars in which every finished session ends at its official close.
        An auction sets that after the last trade (on NSE since December 2026 a typical
        0.16% away, research/close.py), and it is the close everyone quotes: a forecast
        of today's close has to leave room for it."""
        if bars.empty:
            return bars
        out, official = bars.copy(), {ts.date(): float(c) for ts, c in close.items()}
        running = self.cal.now().date() if self.cal.is_open() else None
        last = pd.Series(np.arange(len(out)), index=out.index).groupby(out.index.date).last()
        col = {k: out.columns.get_loc(k) for k in ("high", "low", "close")}
        for d, i in last.items():
            c, px = official.get(d), float(out.iat[i, col["close"]])
            whole = out.index[i] >= self.cal.session_close(d) - timedelta(minutes=5)
            if d != running and whole and c and abs(c / px - 1) < 0.03:  # more than that is a bad row, not an auction
                out.iat[i, col["close"]] = c
                out.iat[i, col["high"]] = max(float(out.iat[i, col["high"]]), c)
                out.iat[i, col["low"]] = min(float(out.iat[i, col["low"]]), c)
        return out

    def inputs(self) -> dict:
        """Everything train() and forecast() read, fetched in one go (network I/O,
        so the engine calls this on its own thread and passes the result in)."""
        return {"daily": self._daily_inputs(), "intraday": self._intraday_inputs()}

    def _ifeat(self, bars: pd.DataFrame, vix: pd.Series) -> pd.DataFrame:
        return intraday_features(bars, vix, self.cal.open_minute, self.cal.session_minutes)

    @staticmethod
    def _vix_on_index(vix: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
        """Previous session's VIX close mapped onto an intraday index (no look-ahead)."""
        v = vix.copy()
        v.index = pd.Index([d.date() for d in v.index])
        v = v[~v.index.duplicated(keep="last")].shift(1)
        return pd.Series(pd.Index(idx.date).map(v), index=idx, dtype=float).ffill()

    # ---------------- training ----------------
    def train(self, force: bool = False, inputs: dict | None = None) -> None:
        inputs = inputs or {}
        with self._lock:
            now = time.time()
            if force or now - self.trained_at.get("daily", 0) > 6 * 3600:
                idx, vix, cues = inputs.get("daily") or self._daily_inputs()
                if len(idx) > 400:
                    idx = self._complete_daily(idx)
                    f = daily_features(idx, vix, cues, self.cutoffs(idx.index))
                    vix_al = self._align_daily(vix, idx.index)
                    self.daily_model = MultiHorizonForecaster(DAILY_H, self.daily_bpy, 20,
                                                              vol_model=self.s.daily_vol_model).fit(f, idx["close"], vix_al)
                    self.gap_model = GapModel().fit(f, gaps(idx["open"], idx["close"]))
                    self.trained_at["daily"] = now
                    log.info("%s daily model trained on %d rows", self.m.id, len(idx))
            if force or now - self.trained_at.get("intraday", 0) > 1800:
                bars, vix = inputs.get("intraday") or self._intraday_inputs()
                if len(bars) > 600:
                    f = self._ifeat(bars, vix)
                    v = self._vix_on_index(vix, bars.index)
                    self.intraday_model = MultiHorizonForecaster(
                        self.intraday_h, self.intraday_bpy, 36, vol_model=self.s.intraday_vol_model).fit(f, bars["close"], v)
                    self.trained_at["intraday"] = now
                    log.info("%s intraday model trained on %d bars", self.m.id, len(bars))

    @staticmethod
    def _align_daily(series: pd.Series, idx: pd.DatetimeIndex) -> pd.Series:
        s = series.copy()
        s.index = pd.Index([d.date() for d in s.index])
        s = s[~s.index.duplicated(keep="last")]
        return pd.Series(pd.Index(idx.date).map(s), index=idx, dtype=float).ffill()

    def _complete_daily(self, df: pd.DataFrame) -> pd.DataFrame:
        """Drop today's daily bar until the market has closed: it is still forming."""
        now = self.cal.now()
        if len(df) and df.index[-1].date() == now.date() and now <= self.cal.session_close(now.date()):
            return df.iloc[:-1]
        return df

    # ---------------- forecasting ----------------
    def forecast(self, news_sentiment: float = 0.0, inputs: dict | None = None) -> dict:
        inputs = inputs or {}
        if self.daily_model is None or self.intraday_model is None:
            self.train(inputs=inputs)
        now = self.cal.now()
        # Sentiment overlay: |s|<=1 shifts the 1-day median by at most 0.15 sigma.
        # This is a deliberately small, hand-set prior until enough logged
        # sentiment history exists to fit it (see storage.prediction_log).
        news_shift = 0.15 * float(np.clip(news_sentiment, -1, 1))
        out: dict = {"generated_at": now.isoformat(), "market": self.m.id, "index_name": self.m.index_name,
                     "symbol": self.m.index_symbol, "market_open": self.cal.is_open(now),
                     "data_source": self.p.name, "news_shift_sigma": news_shift,
                     "session_bars": self.session_bars}

        bars, vix = inputs.get("intraday") or self._intraday_inputs()
        spot = last = float(bars["close"].iloc[-1]) if len(bars) else None
        out["spot"] = spot
        out["last_bar"] = bars.index[-1].isoformat() if len(bars) else None

        # ---- intraday path -----
        intraday_fc = None
        if self.intraday_model and self.intraday_model.fits and len(bars):
            f = self._ifeat(bars, vix)
            v = self._vix_on_index(vix, bars.index)
            intraday_fc = self.intraday_model.predict_last(f, bars["close"], v, news_shift / 2)
            n = self.session_bars
            # quantile log-returns for each of the next n bars, from the model's
            # own volatility for each exact horizon (the overnight gap included
            # only beyond today's close)
            paths = self.intraday_model.path(f, bars["close"], v, n, news_shift / 2)
            times = future_bar_times(bars.index[-1], n, self.cal)
            out["intraday"] = {
                "from": last,
                "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close}
                            for ts, r in bars.tail(n * 3).iterrows()],
                "path": [{"t": int(ts.timestamp()), **{f"q{int(q*100):02d}": float(last * np.exp(paths[q][i])) for q in QUANTILES}}
                         for i, ts in enumerate(times)],
                "horizons": {str(h): self._fmt(d, last) for h, d in intraday_fc.items()},
                "skill": self.intraday_model.skill_summary(),
            }

        # ---- daily path -----
        idx, dvix, cues = inputs.get("daily") or self._daily_inputs()
        complete = self._complete_daily(idx)
        if self.daily_model and self.daily_model.fits and len(complete):
            f = daily_features(complete, dvix, cues, self.cutoffs(complete.index))
            vix_al = self._align_daily(dvix, complete.index)
            dfc = self.daily_model.predict_last(f, complete["close"], vix_al, news_shift)
            base_close = float(complete["close"].iloc[-1])
            base_date = complete.index[-1].date()
            open_today = out["market_open"]
            if not open_today and (not len(bars) or bars.index[-1].date() <= base_date):
                out["spot"] = spot = base_close  # shut: count from the official close, as every quoted change does
            days = self.cal.next_trading_days(base_date, 10)
            daily_points = []
            today_q = None
            if open_today and intraday_fc and spot:
                # anchor on the intraday model's view of today's close
                bars_left, step = len([t for t in self.cal.session_bar_times(now.date()) if t > bars.index[-1]]), paths
                if not bars_left:  # in the last bar only its end and the auction are still to come: what a last bar brings
                    fi, vi = self._ifeat(bars, vix), self._vix_on_index(vix, bars.index)
                    bars_left, step = 1, self.intraday_model.path(fi.iloc[:-1], bars["close"].iloc[:-1], vi.iloc[:-1], 1, news_shift / 2)
                today_q = {q: float(np.log(spot / base_close) + step[q][min(bars_left, len(step[q])) - 1])
                           for q in QUANTILES}
            # P(up) is quoted against the live spot (what a trader compares with now)
            to_spot = math.log((spot or base_close) / base_close)
            first = today_q or self._ret_q_at(dfc, 1)
            for k, d in enumerate(days, start=1):
                q = first if k == 1 else add_returns(first, later_days(self._ret_q_at(dfc, 1, "flat_q"), self._ret_q_at(dfc, k, "flat_q")))
                daily_points.append({
                    "date": d.isoformat(),
                    "t": int(self.cal.session_close(d).timestamp()),
                    **{f"q{int(qq*100):02d}": float(base_close * np.exp(q[qq])) for qq in QUANTILES},
                    "p_up": _p_up_from_q({qq: v - to_spot for qq, v in q.items()}),
                    "label": "today" if (open_today and k == 1) else None,
                })
            out["daily"] = {
                "base_date": base_date.isoformat(), "base_close": base_close,
                "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close}
                            for ts, r in idx.tail(180).iterrows()],
                "path": daily_points,
                "skill": self.daily_model.skill_summary(),
            }
            out["headline"] = self._headline(daily_points, open_today, spot or base_close)
            if not open_today:
                out["open"] = self._likely_open(f, base_close, days[0], daily_points[0])
        return out

    def _likely_open(self, f: pd.DataFrame, base_close: float, day, point: dict) -> dict | None:
        """Where the next session is likely to open: the part of the forecast that
        will be in the price before anyone can trade."""
        m = self.gap_model
        g = m.predict(f.tail(1)) if m is not None and m.beta is not None and m.explained >= WORTH else None
        if g is None:
            return None
        g = float(g[0])
        return {"date": day.isoformat(), "level": base_close * math.exp(g), "gap_pct": 100 * (math.exp(g) - 1),
                "low50": base_close * math.exp(g + m.q[0]), "high50": base_close * math.exp(g + m.q[1]),
                "left_pct": 100 * (point["q50"] / (base_close * math.exp(g)) - 1)}

    @staticmethod
    def _ret_q_at(dfc: dict, k: int, key: str = "ret_q") -> dict[float, float]:
        """Return quantiles k sessions ahead; key "flat_q": the same with no view on direction."""
        if k in dfc:
            return dict(dfc[k][key])
        hs = sorted(dfc)
        lo = max([h for h in hs if h <= k], default=hs[0])
        hi = min([h for h in hs if h >= k], default=hs[-1])
        if lo == hi:
            scale = math.sqrt(k / lo)
            return {q: v * scale for q, v in dfc[lo][key].items()}
        w = (math.sqrt(k) - math.sqrt(lo)) / (math.sqrt(hi) - math.sqrt(lo))
        return {q: (1 - w) * dfc[lo][key][q] + w * dfc[hi][key][q] for q in QUANTILES}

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
    def run_backtests(self, inputs: dict | None = None) -> dict:
        inputs = inputs or {}
        res, f_daily = {}, None
        idx, vix, cues = inputs.get("daily") or self._daily_inputs()
        idx = self._complete_daily(idx)
        if len(idx) > 600:
            f = f_daily = daily_features(idx, vix, cues, self.cutoffs(idx.index))
            v = self._align_daily(vix, idx.index)
            for h in (1, 2, 5):
                r = walk_forward(f, idx["close"], v, h, self.daily_bpy, 20, min_train=500, step=63,
                                 vol_model=self.s.daily_vol_model, open_=idx["open"])
                r.pop("_frame", None)
                res[f"daily_h{h}"] = r
        bars, dvix = inputs.get("intraday") or self._intraday_inputs()
        if len(bars) > 1500:
            f = self._ifeat(bars, dvix)
            v = self._vix_on_index(dvix, bars.index)
            for h in (12, self.session_bars):
                r = walk_forward(f, bars["close"], v, h, self.intraday_bpy, 36, min_train=900,
                                 step=5 * self.session_bars, vol_model=self.s.intraday_vol_model)
                r.pop("_frame", None)
                res[f"intraday_h{h}"] = r
            r = walk_forward_to_close(f, bars["close"], v, self.intraday_h, self.intraday_bpy, 36, min_train=900,
                                      step=5 * self.session_bars, vol_model=self.s.intraday_vol_model)
            r.pop("_frame", None)
            res["intraday_to_close"] = r
        self.backtests = {"generated_at": self.cal.now().isoformat(), "market": self.m.id,
                          "index_name": self.m.index_name, "results": res,
                          "open": score(walk_forward_gap(f_daily, idx["open"], idx["close"])) if f_daily is not None else None}
        return self.backtests
