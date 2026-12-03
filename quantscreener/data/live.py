"""Live data: Yahoo Finance (prices and fundamentals for NSE and US listings)
plus the NSE website (Nifty option chain, FII/DII flows). Both are free and
need no key. Symbols are Yahoo symbols (RELIANCE.NS, AAPL, ^NSEI, ^GSPC) and
bars keep the exchange's own time zone. Yahoo intraday data is delayed by a
minute or so; for tick-level data plug in a broker feed (Zerodha Kite, Upstox,
Dhan or Angel SmartAPI in India; Alpaca, Polygon or Interactive Brokers in the
US) by implementing the same methods.
"""
from __future__ import annotations

import logging
import threading
import time as _time
from datetime import datetime

import httpx
import pandas as pd

from .base import IST, Quote, normalize_ohlcv

log = logging.getLogger(__name__)


class _TTLCache:
    def __init__(self):
        self._d: dict = {}
        self._lock = threading.Lock()

    def get(self, key, ttl: float):
        with self._lock:
            v = self._d.get(key)
            if v and _time.time() - v[0] < ttl:
                return v[1]
        return None

    def put(self, key, value):
        with self._lock:
            self._d[key] = (_time.time(), value)


class LiveProvider:
    name = "live"

    def __init__(self):
        import yfinance as yf  # imported lazily so synthetic mode needs no network libs

        self._yf = yf
        self._cache = _TTLCache()
        self._nse = NSEClient()

    # ---- prices ---------------------------------------------------------
    def history(self, symbol: str, interval: str = "1d", period: str = "5y") -> pd.DataFrame:
        ttl = 60 if interval.endswith("m") else 3600
        key = ("h", symbol, interval, period)
        hit = self._cache.get(key, ttl)
        if hit is not None:
            return hit
        try:
            raw = self._yf.Ticker(symbol).history(
                period=period, interval=interval, auto_adjust=True, prepost=False
            )
            df = normalize_ohlcv(raw)
        except Exception as e:  # network / symbol errors must not kill the engine
            log.warning("history(%s,%s) failed: %s", symbol, interval, e)
            df = normalize_ohlcv(None)
        self._cache.put(key, df)
        return df

    def quote(self, symbol: str) -> Quote | None:
        df = self.history(symbol, "5m", "5d")
        daily = self.history(symbol, "1d", "1mo")
        if df.empty or daily.empty:
            return None
        last = df.iloc[-1]
        today = df.index[-1].date()
        prev = daily[daily.index.date < today]
        prev_close = float(prev["close"].iloc[-1]) if len(prev) else float(daily["close"].iloc[0])
        price = float(last["close"])
        return Quote(symbol, price, prev_close, df.index[-1].to_pydatetime(),
                     100 * (price / prev_close - 1))

    # ---- fundamentals ---------------------------------------------------
    def fundamentals(self, symbol: str) -> dict:
        key = ("f", symbol)
        hit = self._cache.get(key, 6 * 3600)
        if hit is not None:
            return hit
        out: dict = {}
        try:
            t = self._yf.Ticker(symbol)
            info = t.info or {}
            fields = [
                "longName", "sector", "industry", "marketCap", "trailingPE", "forwardPE",
                "priceToBook", "pegRatio", "trailingEps", "forwardEps", "bookValue",
                "returnOnEquity", "returnOnAssets", "debtToEquity", "currentRatio",
                "revenueGrowth", "earningsGrowth", "profitMargins", "operatingMargins",
                "freeCashflow", "totalRevenue", "dividendYield", "beta",
                "targetMeanPrice", "targetHighPrice", "targetLowPrice",
                "numberOfAnalystOpinions", "recommendationMean", "heldPercentInsiders",
                "heldPercentInstitutions", "fiftyTwoWeekHigh", "fiftyTwoWeekLow",
                "currentPrice", "enterpriseToEbitda", "longBusinessSummary", "currency", "exchange",
                "earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd",
            ]
            out = {k: info.get(k) for k in fields if info.get(k) is not None}
            try:
                fin = t.quarterly_income_stmt
                if fin is not None and not fin.empty:
                    rows = {}
                    for label in ["Total Revenue", "Net Income", "Operating Income", "Diluted EPS"]:
                        if label in fin.index:
                            s = fin.loc[label].dropna().sort_index()
                            rows[label] = {str(k.date()): float(v) for k, v in s.tail(8).items()}
                    out["quarterly"] = rows
            except Exception:
                pass
        except Exception as e:
            log.warning("fundamentals(%s) failed: %s", symbol, e)
        self._cache.put(key, out)
        return out

    # ---- NSE ------------------------------------------------------------
    def option_chain(self, symbol: str = "NIFTY") -> dict | None:
        key = ("oc", symbol)
        hit = self._cache.get(key, 120)
        if hit is not None:
            return hit
        oc = self._nse.option_chain(symbol)
        if oc:
            self._cache.put(key, oc)
        return oc

    def institutional_flows(self) -> dict | None:
        key = ("fii",)
        hit = self._cache.get(key, 1800)
        if hit is not None:
            return hit
        f = self._nse.fii_dii()
        if f:
            self._cache.put(key, f)
        return f


class NSEClient:
    """Minimal client for nseindia.com JSON endpoints. NSE requires browser-like
    headers and cookies from a prior page visit; it also rate limits, so callers
    should cache results (LiveProvider does)."""

    BASE = "https://www.nseindia.com"
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                      "Chrome/126.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/option-chain",
    }

    def __init__(self):
        self._client: httpx.Client | None = None
        self._warm_at = 0.0

    def _session(self) -> httpx.Client:
        if self._client is None or _time.time() - self._warm_at > 600:
            if self._client:
                self._client.close()
            self._client = httpx.Client(headers=self.HEADERS, timeout=15, follow_redirects=True)
            try:
                self._client.get(f"{self.BASE}/option-chain")
            except Exception as e:
                log.info("NSE warm-up failed: %s", e)
            self._warm_at = _time.time()
        return self._client

    def _get(self, path: str) -> dict | list | None:
        for attempt in range(2):
            try:
                r = self._session().get(f"{self.BASE}{path}")
                if r.status_code == 200:
                    return r.json()
                self._warm_at = 0  # force new cookies
            except Exception as e:
                log.info("NSE %s attempt %d failed: %s", path, attempt, e)
                self._warm_at = 0
        return None

    def option_chain(self, symbol: str = "NIFTY") -> dict | None:
        # NSE has moved this endpoint before; try the current and legacy paths.
        data = None
        meta = self._get(f"/api/option-chain-contract-info?symbol={symbol}")
        expiries = (meta or {}).get("expiryDates") if isinstance(meta, dict) else None
        if expiries:
            data = self._get(f"/api/option-chain-v3?type=Indices&symbol={symbol}&expiry={expiries[0]}")
        if not data:
            data = self._get(f"/api/option-chain-indices?symbol={symbol}")
        if not isinstance(data, dict) or "records" not in data:
            return None
        rec = data["records"]
        expiry = (expiries[0] if expiries else (rec.get("expiryDates") or [None])[0])
        rows = []
        for item in rec.get("data", []):
            if expiry and item.get("expiryDate", item.get("expiryDates")) not in (expiry, None):
                continue
            ce, pe = item.get("CE") or {}, item.get("PE") or {}
            rows.append({
                "strike": float(item.get("strikePrice")),
                "ce_oi": float(ce.get("openInterest") or 0), "ce_chg_oi": float(ce.get("changeinOpenInterest") or 0),
                "ce_iv": float(ce.get("impliedVolatility") or 0), "ce_ltp": float(ce.get("lastPrice") or 0),
                "ce_volume": float(ce.get("totalTradedVolume") or 0),
                "pe_oi": float(pe.get("openInterest") or 0), "pe_chg_oi": float(pe.get("changeinOpenInterest") or 0),
                "pe_iv": float(pe.get("impliedVolatility") or 0), "pe_ltp": float(pe.get("lastPrice") or 0),
                "pe_volume": float(pe.get("totalTradedVolume") or 0),
            })
        if not rows:
            return None
        return {
            "symbol": symbol,
            "spot": float(rec.get("underlyingValue") or 0),
            "expiry": expiry,
            "timestamp": rec.get("timestamp") or datetime.now(IST).isoformat(),
            "rows": sorted(rows, key=lambda r: r["strike"]),
            "source": "nse",
        }

    def fii_dii(self) -> dict | None:
        data = self._get("/api/fiidiiTradeReact")
        if not isinstance(data, list):
            return None
        out = {"date": None}
        for row in data:
            cat = (row.get("category") or "").upper()
            key = "fii" if "FII" in cat or "FPI" in cat else "dii" if "DII" in cat else None
            if key:
                try:
                    out[f"{key}_net"] = float(str(row.get("netValue")).replace(",", ""))
                except ValueError:
                    pass
                out["date"] = row.get("date")
        return out if len(out) > 1 else None
