"""Deterministic synthetic markets (India and US) so the whole stack runs offline.

The generated data has realistic properties (volatility clustering, a common
market factor per country with stock betas, intraday U-shaped volume, a VIX
that tracks realised vol and moves against the market) and a few weak,
deliberately planted effects (short-term momentum, a value premium) so that
models have something modest to find. Today's session is revealed bar by bar
against the wall clock in each exchange's own time zone, so the dashboard
"moves" in demo mode exactly as it would live: NSE 09:15-15:30 IST, NYSE
09:30-16:00 ET (13:00 on half-days).
"""
from __future__ import annotations

import zlib
from datetime import date, datetime, timedelta
from functools import lru_cache

import numpy as np
import pandas as pd

from .base import IST, NSE, NYSE, Calendar, Quote, now_ist
from ..universe import (BANKNIFTY_INDEX, INDIA_VIX, NIFTY50, NIFTY_INDEX, SP500_INDEX, US_LARGE_CAP, US_VIX)

YEARS = 6
# One fixed synthetic history per symbol: stable from day to day, so logged
# forecasts can be scored against outcomes, and today's session ends exactly at
# the daily close that tomorrow's history shows.
SPAN_START = date(2019, 1, 1)
ANCHOR = pd.Timestamp("2026-01-02")  # prices are scaled to their base level here
CAL: dict[str, Calendar] = {"IN": NSE, "US": NYSE}
VIX = {"IN": INDIA_VIX, "US": US_VIX}
INDEX_PARAMS = {
    # symbol: (beta to the country factor, idiosyncratic daily vol, price level)
    NIFTY_INDEX: (1.0, 0.0, 24000.0), BANKNIFTY_INDEX: (1.25, 0.004, 51000.0),
    SP500_INDEX: (1.0, 0.0, 6850.0), "^IXIC": (1.2, 0.003, 23500.0), "^DJI": (0.9, 0.0025, 48000.0),
    "^RUT": (1.15, 0.005, 2450.0), "^BSESN": (0.98, 0.0015, 80000.0), "^CRSLDX": (1.03, 0.002, 23000.0), "^NDX": (1.25, 0.004, 25500.0),
}
VIX_LIKE = {"^VXN": 1.25, "^VIX1D": 0.9}  # other US volatility indices: scaled copies of the VIX
FACTOR = {  # GARCH(1,1) country factor: drift, starting daily vol
    "IN": (0.00045, 0.011), "US": (0.00040, 0.010),
}


def _span_end(d: date) -> date:
    return date(max(2028, d.year + 2), 12, 31)


def _seed(*parts) -> int:
    return zlib.crc32("|".join(map(str, parts)).encode()) & 0x7FFFFFFF


def _market(symbol: str) -> str:
    from ..markets import market_of_yahoo  # local import: markets imports this package
    return market_of_yahoo(symbol)


def _base(symbol: str) -> str:
    """Seed key: RELIANCE.NS -> RELIANCE (keeps the India demo data stable)."""
    return symbol[:-3] if symbol.endswith(".NS") else symbol


def _trading_days(start: date, end: date, cal: Calendar) -> pd.DatetimeIndex:
    days = pd.bdate_range(start, end)
    return pd.DatetimeIndex([d for d in days if cal.is_trading_day(d.date())])


@lru_cache(maxsize=8)
def _market_factor(mkt: str, span_end: date) -> pd.DataFrame:
    days = _trading_days(SPAN_START, span_end, CAL[mkt])
    rng = np.random.default_rng(_seed("market") if mkt == "IN" else _seed("market", mkt))
    drift, vol0 = FACTOR[mkt]
    n = len(days)
    ret = np.zeros(n)
    var = np.zeros(n)
    var[0] = vol0 ** 2
    omega, alpha, beta = 0.000002, 0.09, 0.89  # GARCH(1,1)
    z = rng.standard_t(df=5, size=n) / np.sqrt(5 / 3)
    for t in range(n):
        if t:
            var[t] = omega + alpha * ret[t - 1] ** 2 + beta * var[t - 1]
        mom = 0.06 * ret[t - 1] if t else 0.0  # weak autocorrelation
        ret[t] = drift + mom + np.sqrt(var[t]) * z[t]
    vix = np.sqrt(var) * np.sqrt(252) * 100 * (1.05 + 0.05 * rng.standard_normal(n))
    return pd.DataFrame({"ret": ret, "vol": np.sqrt(var), "vix": np.clip(vix, 9, 60)}, index=days)


@lru_cache(maxsize=512)
def _stock_params(symbol: str) -> dict:
    if symbol in INDEX_PARAMS:
        b, idio, base = INDEX_PARAMS[symbol]
        return {"beta": b, "idio": idio, "base": base, "value": 0.0, "quality": 0.0}
    us = _market(symbol) == "US"
    rng = np.random.default_rng(_seed("params", _base(symbol)))
    lo, hi = (25, 900) if us else (150, 9000)
    return {
        "beta": float(rng.uniform(0.6, 1.5)),
        "idio": float(rng.uniform(0.008, 0.02)),
        "base": float(np.exp(rng.uniform(np.log(lo), np.log(hi)))),
        "value": float(rng.normal()),    # latent cheapness, drives a small premium
        "quality": float(rng.normal()),
    }


@lru_cache(maxsize=1024)
def _daily_full(symbol: str, span_end: date) -> pd.DataFrame:
    """Daily OHLCV over the whole fixed span (including future dates, which
    callers never reveal beyond the current session)."""
    m = _market(symbol)
    if symbol in VIX_LIKE:
        v = _daily_full(US_VIX, span_end).copy()
        v[["open", "high", "low", "close"]] *= VIX_LIKE[symbol]
        return v
    mkt = _market_factor(m, span_end)
    if symbol == VIX[m]:
        v = mkt["vix"].to_numpy()
        o = np.r_[v[0], v[:-1]] * np.exp(np.random.default_rng(_seed("vixopen", m)).normal(0, 0.02, len(v)))
        return pd.DataFrame({"open": o, "high": np.maximum(o, v) * 1.03, "low": np.minimum(o, v) * 0.97,
                             "close": v, "volume": 0.0}, index=mkt.index)
    p = _stock_params(symbol)
    rng = np.random.default_rng(_seed("daily", _base(symbol)))
    n = len(mkt)
    idio = p["idio"] * rng.standard_t(df=4, size=n) / np.sqrt(2)
    drift = 0.00012 * p["value"] + 0.00006 * p["quality"]
    r = p["beta"] * mkt["ret"].to_numpy() + idio + drift
    # short-term (10d) momentum in the idiosyncratic part
    for t in range(10, n):
        r[t] += 0.03 * idio[t - 10:t].mean()
    cum = np.cumsum(r)
    close = p["base"] * np.exp(cum - cum[int(mkt.index.searchsorted(ANCHOR))])
    open_ = close * np.exp(rng.normal(0, 0.003, n))
    open_[1:] = close[:-1] * np.exp(rng.normal(0, 0.004, n - 1) + 0.3 * r[1:])
    span = np.abs(rng.normal(0, 1, n)) * mkt["vol"].to_numpy() * 0.8 + 0.002
    high = np.maximum(open_, close) * (1 + span / 2)
    low = np.minimum(open_, close) * (1 - span / 2)
    vol = np.exp(rng.normal(np.log(2e6 if not symbol.startswith("^") else 2.5e8), 0.4, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": vol}, index=mkt.index)


def _intraday_session(symbol: str, d: date, open_: float, close: float, daily_vol: float,
                      cal: Calendar) -> pd.DataFrame:
    """Brownian bridge from open to close with U-shaped vol and volume."""
    times = cal.session_bar_times(d, 5)
    n = len(times)
    rng = np.random.default_rng(_seed("intra", _base(symbol), d.isoformat()))
    u = np.linspace(0, 1, n)
    shape = 1.0 + 1.2 * (u - 0.5) ** 2 * 4  # higher vol at open/close
    steps = rng.standard_normal(n) * shape
    steps *= daily_vol / np.sqrt((shape ** 2).sum())
    walk = np.cumsum(steps)
    bridge = walk - u * walk[-1]
    logp = np.log(open_) + u * (np.log(close) - np.log(open_)) + bridge
    c = np.exp(logp)
    o = np.empty(n)
    o[0] = open_
    o[1:] = c[:-1]
    wig = np.abs(rng.normal(0, daily_vol / np.sqrt(n) * 0.6, n))
    h = np.maximum(o, c) * (1 + wig)
    l = np.minimum(o, c) * (1 - wig)
    v = np.exp(rng.normal(0, 0.3, n)) * shape ** 2 * 1e5
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}, index=times)


def _session(symbol: str, d: date, span_end: date, m: str) -> pd.DataFrame:
    """The 5-minute bars of session `d`, consistent with that day's daily bar."""
    full = _daily_full(symbol, span_end)
    i = full.index.get_loc(pd.Timestamp(d))
    o, c = float(full["open"].iloc[i]), float(full["close"].iloc[i])
    if symbol == VIX[m]:
        dv = 0.04
    else:
        mvol = float(_market_factor(m, span_end)["vol"].iloc[i])
        dv = max(mvol * _stock_params(symbol)["beta"] * 0.9, 0.003)
    return _intraday_session(symbol, d, o, c, dv, CAL[m])


class SyntheticProvider:
    name = "synthetic"

    def __init__(self, clock=now_ist):
        self._clock = clock

    def _frames(self, symbol: str):
        m = _market(symbol)
        cal = CAL[m]
        now = self._clock().astimezone(cal.tz)
        today = now.date()
        span = _span_end(today)
        full = _daily_full(symbol, span)
        prev = cal.previous_trading_day(today)
        daily = full[full.index <= pd.Timestamp(prev)]
        daily = daily[daily.index >= pd.Timestamp(prev - timedelta(days=365 * YEARS))]
        today_bars = None
        if cal.is_trading_day(today) and now.time() >= cal.open:
            bars = _session(symbol, today, span, m)
            today_bars = bars[bars.index <= now - timedelta(minutes=5)]
            if today_bars.empty:
                today_bars = bars.iloc[:1]
        return daily, today_bars, cal, span

    def history(self, symbol: str, interval: str = "1d", period: str = "5y") -> pd.DataFrame:
        daily, today_bars, cal, span = self._frames(symbol)
        m = _market(symbol)
        if interval == "1d":
            out = daily.copy()
            out.index = out.index.tz_localize(cal.tz) + pd.Timedelta(hours=cal.open.hour, minutes=cal.open.minute)
            if today_bars is not None and len(today_bars):
                row = pd.DataFrame({
                    "open": [today_bars["open"].iloc[0]], "high": [today_bars["high"].max()],
                    "low": [today_bars["low"].min()], "close": [today_bars["close"].iloc[-1]],
                    "volume": [today_bars["volume"].sum()],
                }, index=[today_bars.index[0]])
                out = pd.concat([out, row])
            return _trim(out, period)
        if interval in ("5m", "15m"):
            n_days = {"1d": 1, "5d": 5, "1mo": 22, "60d": 60}.get(period, 22)
            frames = [_session(symbol, d.date(), span, m) for d in daily.index[-n_days:]]
            if today_bars is not None:
                frames.append(today_bars)
            out = pd.concat(frames)
            if interval == "15m":
                out = out.resample("15min", origin="start_day", offset="15min").agg(
                    {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}).dropna()
            return out
        raise ValueError(f"unsupported interval {interval}")

    def quote(self, symbol: str) -> Quote | None:
        daily, today_bars, cal, _ = self._frames(symbol)
        if today_bars is not None and len(today_bars):
            price, prev = float(today_bars["close"].iloc[-1]), float(daily["close"].iloc[-1])
            ts = today_bars.index[-1].to_pydatetime()
        else:
            price, prev = float(daily["close"].iloc[-1]), float(daily["close"].iloc[-2])
            d = daily.index[-1].date()
            ts = datetime.combine(d, cal.close_time(d), cal.tz)
        return Quote(symbol, price, prev, ts, 100 * (price / prev - 1))

    def fundamentals(self, symbol: str) -> dict:
        p = _stock_params(symbol)
        base = _base(symbol)
        us = _market(symbol) == "US"
        rng = np.random.default_rng(_seed("fund", base))
        q = self.quote(symbol)
        price = q.price if q else p["base"]
        sector = (US_LARGE_CAP if us else NIFTY50).get(base, "Other")
        sector_pe = (14 + (_seed(sector) % 26)) if us else (18 + (_seed(sector) % 30))
        pe = float(np.clip(sector_pe * np.exp(-0.35 * p["value"] + rng.normal(0, 0.15)), 5, 120))
        eps = price / pe
        growth = float((0.09 if us else 0.12) + 0.06 * p["quality"] + rng.normal(0, 0.05))
        roe = float(np.clip(0.15 + 0.06 * p["quality"] + rng.normal(0, 0.03), -0.1, 0.6))
        target = price * float(np.exp(0.05 * p["value"] + 0.04 * p["quality"] + rng.normal(0.06, 0.08)))
        rev = float(np.exp(rng.uniform(np.log(5e9), np.log(4e11)) if us else rng.uniform(np.log(5e10), np.log(5e12))))
        # next quarterly results: a fixed phase per company in a 91-day cycle
        today = self._clock().date()
        days_to = (_seed("earn", base) % 91 - (today - date(2026, 1, 1)).days) % 91
        cal = CAL["US" if us else "IN"]
        ed = today + timedelta(days=int(days_to))
        while not cal.is_trading_day(ed):  # results come out on trading days
            ed += timedelta(days=1)
        earn = datetime.combine(ed, cal.close, cal.tz)
        return {
            "longName": f"{base.title()} {'Inc.' if us else 'Ltd'} (synthetic)", "sector": sector,
            "currency": "USD" if us else "INR", "marketCap": rev * 3,
            "trailingPE": pe, "forwardPE": pe / (1 + growth), "priceToBook": float(np.clip(pe * roe, 0.5, 40)),
            "trailingEps": eps, "forwardEps": eps * (1 + growth), "bookValue": price / max(pe * roe, 0.5),
            "returnOnEquity": roe, "debtToEquity": float(np.clip(rng.gamma(2, 30) - 20 * p["quality"], 0, 300)),
            "revenueGrowth": growth * 0.9, "earningsGrowth": growth,
            "profitMargins": float(np.clip(0.12 + 0.05 * p["quality"], 0.01, 0.5)),
            "operatingMargins": float(np.clip(0.18 + 0.05 * p["quality"], 0.02, 0.6)), "freeCashflow": rev * 0.08,
            "totalRevenue": rev, "dividendYield": float(np.clip(rng.normal(1.5 if us else 1.2, 0.8), 0, 6)),
            "beta": p["beta"], "targetMeanPrice": target, "targetHighPrice": target * 1.15,
            "targetLowPrice": target * 0.85, "numberOfAnalystOpinions": int(rng.integers(8, 40)),
            "recommendationMean": float(np.clip(2.3 - 0.4 * p["value"], 1, 5)),
            "earningsTimestamp": int(earn.timestamp()),
            "currentPrice": price, "longBusinessSummary": "Synthetic company used for offline demos.",
        }

    def equity_atm_iv(self, symbol: str) -> dict | None:
        """At-the-money implied vol of a US stock's options (synthetic: its
        recent realised vol with a premium and noise)."""
        h = self.history(symbol, "1d", "6mo")
        if len(h) < 30:
            return None
        rv = float(np.log(h["close"]).diff().tail(20).std() * np.sqrt(252))
        rng = np.random.default_rng(_seed("iv", symbol, self._clock().date().isoformat()))
        return {"iv": rv * float(rng.uniform(1.0, 1.3)), "expiry": None, "date": self._clock().date().isoformat(),
                "source": "synthetic"}

    def option_chain(self, symbol: str = "NIFTY") -> dict | None:
        """Nifty weekly chain (India only; the US side of the app is equity-only)."""
        if symbol != "NIFTY":
            return None
        from ..config import get_settings
        from ..options.analytics import bs_price  # local import avoids a cycle

        q = self.quote(NIFTY_INDEX)
        vix = self.quote(INDIA_VIX)
        spot = q.price
        iv0 = (vix.price if vix else 14) / 100
        now = self._clock().astimezone(IST)
        exp = NSE.next_weekly_expiry(now.date(), get_settings().weekly_expiry_weekday)
        t = max((NSE.session_close(exp) - now).total_seconds(), 3600) / (365 * 86400)
        rng = np.random.default_rng(_seed("oc", now.date().isoformat(), now.hour))
        atm = round(spot / 50) * 50
        rows = []
        for k in np.arange(atm - 1500, atm + 1550, 50):
            m = np.log(k / spot)
            iv = iv0 * (1 + 0.8 * m * m * 100 - 0.25 * m * 10)  # skew + smile
            dist = abs(k - spot) / (spot * iv0 * np.sqrt(max(t, 1 / 365)))
            base_oi = 4e6 * np.exp(-0.5 * dist ** 2 / 4) * rng.uniform(0.6, 1.4)
            round_bonus = 1.8 if k % 500 == 0 else 1.3 if k % 100 == 0 else 1.0
            ce_oi = base_oi * round_bonus * (1.4 if k > spot else 0.5)
            pe_oi = base_oi * round_bonus * (1.4 if k < spot else 0.5)
            rows.append({
                "strike": float(k),
                "ce_oi": ce_oi, "ce_chg_oi": ce_oi * rng.normal(0.1, 0.2), "ce_iv": iv * 100,
                "ce_ltp": bs_price(spot, k, t, 0.065, iv, "C"), "ce_volume": ce_oi * rng.uniform(2, 6),
                "pe_oi": pe_oi, "pe_chg_oi": pe_oi * rng.normal(0.1, 0.2), "pe_iv": iv * 100,
                "pe_ltp": bs_price(spot, k, t, 0.065, iv, "P"), "pe_volume": pe_oi * rng.uniform(2, 6),
            })
        return {"symbol": symbol, "spot": spot, "expiry": exp.strftime("%d-%b-%Y"),
                "timestamp": now.isoformat(), "rows": rows, "source": "synthetic"}

    def institutional_flows(self) -> dict | None:
        """FII/DII net cash-market flows (India)."""
        d = self._clock().astimezone(IST).date().isoformat()
        rng = np.random.default_rng(_seed("fii", d))
        return {"date": d, "fii_net": float(rng.normal(-500, 2000)), "dii_net": float(rng.normal(800, 1500))}


def _trim(df: pd.DataFrame, period: str) -> pd.DataFrame:
    days = {"1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731, "5y": 1827, "10y": 3653, "max": 100000}.get(period, 1827)
    return df[df.index >= df.index[-1] - pd.Timedelta(days=days)]
