"""Live data: Yahoo Finance (prices and fundamentals for NSE and US listings),
the NSE website (Nifty option chain, FII/DII flows) and, when configured,
Upstox (Nifty option chain for servers NSE blocks). None needs a paid plan.
Symbols are Yahoo symbols (RELIANCE.NS, AAPL, ^NSEI, ^GSPC) and bars keep the
exchange's own time zone.

Built to survive a server's life on free data:
* every Yahoo request goes through one throttle (RateGate) that also pauses
  after a "too many requests" answer instead of hammering;
* each (symbol, interval) series is kept once, at the longest period anyone
  asked for, and on disk; refreshes fetch only the last few bars and merge
  them (a full re-download runs weekly, or at once if a dividend or split
  re-adjusted the history);
* a failed or throttled request serves the last good data, never an empty
  frame;
* live quotes come from Yahoo's streaming feed when it is reachable, which
  costs no REST requests.
"""
from __future__ import annotations

import logging
import re
import threading
import time as _time
import zlib
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import pandas as pd

from .base import IST, NSE, NYSE, RESULTS_WORDS, Quote, normalize_ohlcv
from .cache import DiskCache, RateGate

log = logging.getLogger(__name__)

PERIOD_DAYS = {"1d": 1, "5d": 5, "1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731, "5y": 1827,
               "10y": 3653, "ytd": 366, "max": 36600}
FUND_FIELDS = [
    "longName", "sector", "industry", "marketCap", "trailingPE", "forwardPE",
    "priceToBook", "pegRatio", "trailingEps", "forwardEps", "bookValue",
    "returnOnEquity", "returnOnAssets", "debtToEquity", "currentRatio",
    "revenueGrowth", "earningsGrowth", "profitMargins", "operatingMargins",
    "freeCashflow", "totalRevenue", "dividendYield", "beta",
    "targetMeanPrice", "targetHighPrice", "targetLowPrice",
    "numberOfAnalystOpinions", "recommendationMean", "heldPercentInsiders", "sharesOutstanding", "financialCurrency",
    "heldPercentInstitutions", "fiftyTwoWeekHigh", "fiftyTwoWeekLow",
    "currentPrice", "enterpriseToEbitda", "longBusinessSummary", "currency", "exchange",
    "earningsTimestamp", "earningsTimestampStart", "earningsTimestampEnd",
]


def period_days(period: str) -> int:
    if period in PERIOD_DAYS:
        return PERIOD_DAYS[period]
    if period.endswith("d") and period[:-1].isdigit():
        return int(period[:-1])
    return 366


def _intraday(interval: str) -> bool:
    return interval.endswith("m") or interval.endswith("h")


def _calendar(symbol: str, index):
    """The calendar a stock or an index of the NSE or the New York exchanges trades by;
    None for futures and currencies, which trade around the clock."""
    return None if "=" in symbol else {"Asia/Kolkata": NSE, "America/New_York": NYSE}.get(str(getattr(index, "tz", None)))


def _since_open(symbol: str, index) -> tuple[date, float] | None:
    """Today and the seconds since its session opened (negative before that). None on
    days without a session and where there is no such calendar."""
    cal = _calendar(symbol, index)
    now = cal.now() if cal else None
    if now is None or not cal.is_trading_day(now.date()):
        return None
    return now.date(), (now - datetime.combine(now.date(), cal.open, cal.tz)).total_seconds()


def _keep_sessions(symbol: str, had: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """A newly downloaded history plus our own bars for sessions of the last month it
    lacks. Yahoo can blank a stock's latest bar for a day (102 of 301 on 29 December
    2026), and a whole history downloaded just then would lose that session for good."""
    cal = _calendar(symbol, new.index)
    lost = had[~had.index.isin(new.index) & (had.index >= new.index[-1] - pd.Timedelta(days=31))]
    lost = lost[[cal is not None and cal.is_trading_day(d) for d in lost.index.date]]
    shared = had.index.intersection(new.index)
    shared = shared[shared < lost.index[0]][-5:] if len(lost) else shared[:0]
    if not len(shared):
        return new
    scale = float((new.loc[shared, "close"] / had.loc[shared, "close"]).median())  # a split or dividend since
    return pd.concat([new, lost.assign(**{c: lost[c] * scale for c in ("open", "high", "low", "close")})]).sort_index()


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
    INTRADAY_TTL, DAILY_TTL, FUND_TTL = 60, 900, 24 * 3600

    def __init__(self, settings=None, yf_module=None, cache_dir: str | Path | None = None,
                 gate: RateGate | None = None, stream=None, nse=None, upstox=None):
        if settings is None:
            from ..config import get_settings
            settings = get_settings()
        if yf_module is None:
            import yfinance as yf  # imported lazily so synthetic mode needs no network libs
            yf_module = yf
        self._yf = yf_module
        cache_dir = cache_dir if cache_dir is not None else getattr(settings, "cache_dir", "")
        self._disk = DiskCache(Path(cache_dir) / "yahoo") if cache_dir else None
        self._cache_root = cache_dir
        if cache_dir and hasattr(self._yf, "set_tz_cache_location"):
            # yfinance keeps time zones and cookies on disk; keep them in our volume
            # (the container user has no home directory)
            try:
                loc = Path(cache_dir) / "yfinance"
                loc.mkdir(parents=True, exist_ok=True)
                self._yf.set_tz_cache_location(str(loc))
            except Exception as e:
                log.info("yfinance cache location not set: %s", e)
        self._gate = gate or RateGate(rate=float(getattr(settings, "yahoo_requests_per_second", 2.0)))
        self._series: dict[tuple, dict] = {}
        self._empty_streak = 0
        self._key_locks: dict[tuple, threading.Lock] = defaultdict(threading.Lock)
        self._lock = threading.Lock()
        self._cache = _TTLCache()
        self._fund_lock = threading.Lock()
        self._fund_window = (0.0, 0)  # (window start, refetches of stale fundamentals in it)
        self._fund_per_hour = int(getattr(settings, "fundamentals_refetch_per_hour", 60))
        if stream is None and getattr(settings, "yahoo_stream", False):
            from .stream import YahooStream
            stream = YahooStream()
        self._stream = stream or None
        self._nse = nse if nse is not None else NSEClient()
        token = getattr(settings, "upstox_analytics_token", "")
        if upstox is None and token:
            from .upstox import UpstoxClient
            upstox = UpstoxClient(token)
        self._upstox = upstox
        self.option_source: str | None = None
        self.last_error: str | None = None

    # ---- Yahoo plumbing -------------------------------------------------
    def _rate_limited(self, e: Exception) -> bool:
        exc = getattr(getattr(self._yf, "exceptions", None), "YFRateLimitError", None)
        return (exc is not None and isinstance(e, exc)) or "Too Many Requests" in str(e) or "429" in str(e)

    def _call(self, what: str, fn):
        """Run one Yahoo request through the throttle; None on failure."""
        if self._gate.cooling():
            return None
        try:
            with self._gate:
                out = fn()
            self._gate.ok()
            return out
        except Exception as e:  # network / symbol errors must not kill the engine
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            if self._rate_limited(e):
                self._gate.penalize("Yahoo rate limit")
            else:
                log.warning("%s failed: %s", what, e)
            return None

    def _fetch(self, symbol: str, interval: str, period: str) -> pd.DataFrame | None:
        if self._gate.cooling():
            return None
        raw = self._call(f"history({symbol},{interval},{period})", lambda: self._yf.Ticker(symbol).history(
            period=period, interval=interval, auto_adjust=True, prepost=False))
        df = None if raw is None else normalize_ohlcv(raw)
        # yfinance reports network failures as empty results. Twenty empty answers
        # in a row means Yahoo is unreachable, not twenty delisted stocks: pause
        # (30 s, doubling) instead of spending every refresh on failing requests.
        if df is None or df.empty:
            self._empty_streak += 1
            if self._empty_streak >= 20:
                self._empty_streak = 0
                self._gate.penalize("returned no data 20 times in a row (unreachable?)")
        else:
            self._empty_streak = 0
            # Yahoo has a bar for the day minutes before NSE opens, made from the morning's
            # auction. It isn't a session yet: read as one, it closed trades before the bell.
            if not _intraday(interval) and (at := _since_open(symbol, df.index)) and at[1] < 0:
                df = df[df.index.date < at[0]]
        return df

    @staticmethod
    def _slice(df: pd.DataFrame, days: int) -> pd.DataFrame:
        if df.empty or days >= 36000:
            return df
        return df[df.index >= df.index[-1] - pd.Timedelta(days=days)]

    # ---- prices ---------------------------------------------------------
    def history(self, symbol: str, interval: str = "1d", period: str = "5y") -> pd.DataFrame:
        want = period_days(period)
        key = (symbol, interval)
        ttl = self.INTRADAY_TTL if _intraday(interval) else self.DAILY_TTL
        with self._key_locks[key]:
            e = self._series.get(key)
            if e is None and self._disk is not None:
                got = self._disk.get_frame(key)
                if got is not None:
                    df, meta = got
                    e = self._series[key] = {"df": df, **meta}
            if e is not None and e["days"] >= want:
                age = _time.time() - e["fetched"]
                # daily prices from before the open are out of date once the session has begun
                at = None if _intraday(interval) else _since_open(symbol, e["df"].index)
                if age < ttl and (at is None or not 0 <= at[1] < age or _time.time() - e.get("tried", 0) < ttl / 2):
                    return self._slice(e["df"], want)
            new = self._update(symbol, interval, period, want, e)
            if new is not None:
                e = new
            elif e is not None:
                e["fetched"], e["tried"] = max(e["fetched"], _time.time() - ttl / 2), _time.time()  # retry soon, not on every call
            return self._slice(e["df"], want) if e is not None else normalize_ohlcv(None)

    def _update(self, symbol: str, interval: str, period: str, want: int, e: dict | None) -> dict | None:
        now = _time.time()
        intraday = _intraday(interval)
        merged = None
        full_at = e["full"] if e else 0.0
        if (e is not None and e["days"] >= want and len(e["df"])
                and now - full_at < (2 if intraday else 7) * 86400
                and now - e["fetched"] < (3 if intraday else 25) * 86400):
            new = self._fetch(symbol, interval, "5d" if intraday else "1mo")
            if new is None or new.empty:
                return None
            base = e["df"]
            overlap = base.index.intersection(new.index)
            consistent = len(overlap) >= 1
            if len(overlap) >= 2:
                chk = overlap[:-1]  # the newest shared bar may still have been forming
                drift = (new.loc[chk, "close"] / base.loc[chk, "close"] - 1).abs().max()
                consistent = bool(drift < 0.002)  # a dividend or split re-adjusts history
            if consistent:
                merged = pd.concat([base[~base.index.isin(new.index)], new]).sort_index()
        days = max(want, e["days"] if e else 0)
        per = e["period"] if e is not None and e["days"] >= want else period
        if merged is None:
            full = self._fetch(symbol, interval, per)
            if full is None or full.empty:
                return None
            merged, full_at = full if e is None or intraday else _keep_sessions(symbol, e["df"], full), now
        merged = self._slice(merged, days + 7)
        entry = {"df": merged, "fetched": now, "full": full_at, "period": per, "days": days}
        self._series[(symbol, interval)] = entry
        if self._disk is not None:
            self._disk.put_frame((symbol, interval), merged,
                                 {"fetched": now, "full": full_at, "period": per, "days": days})
        return entry

    def quote(self, symbol: str) -> Quote | None:
        daily = self.history(symbol, "1d", "1mo")
        tick = None
        if self._stream is not None:
            self._stream.watch(symbol)
            tick = self._stream.last(symbol)
        if tick:
            tz = getattr(daily.index, "tz", None) or IST
            ts = datetime.fromtimestamp(tick["ts"], tz)
            prev = tick.get("prev_close")
            if not prev and len(daily):
                before = daily[daily.index.date < ts.date()]
                prev = float(before["close"].iloc[-1]) if len(before) else None
            if prev:
                return Quote(symbol, tick["price"], prev, ts, 100 * (tick["price"] / prev - 1),
                             extra={"source": "stream"})
        df = self.history(symbol, "5m", "5d")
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
    def _fund_budget(self) -> bool:
        """At most N refetches of stale fundamentals an hour (missing ones are
        always fetched)."""
        with self._fund_lock:
            start, n = self._fund_window
            now = _time.time()
            if now - start > 3600:
                start, n = now, 0
            if n >= self._fund_per_hour:
                self._fund_window = (start, n)
                return False
            self._fund_window = (start, n + 1)
            return True

    def fundamentals(self, symbol: str) -> dict:
        key = ("f", symbol)
        hit = self._cache.get(key, self.FUND_TTL)
        if hit is not None:
            return hit
        doc = self._disk.get_json(("fund", symbol)) if self._disk is not None else None
        # each symbol's copy lasts 24-30 h (spread by symbol), so ~250 stocks
        # don't all fall due in the same refresh
        ttl = self.FUND_TTL + (zlib.crc32(symbol.encode()) % 6) * 3600
        if doc and _time.time() - doc.get("_fetched", 0) < ttl:
            out = doc.get("data") or {}
            self._cache.put(key, out)
            return out
        stale = (doc or {}).get("data") or {}
        if self._gate.cooling():
            return stale
        if stale and not self._fund_budget():
            return stale  # due, but this refresh has fetched enough; the next one picks it up
        t = self._yf.Ticker(symbol)
        info = self._call(f"fundamentals({symbol})", lambda: t.info)
        if not info:
            if stale:
                self._cache.put(key, stale)  # keep serving it; try again after the TTL
            return stale
        out = {k: info.get(k) for k in FUND_FIELDS if info.get(k) is not None}
        if len(out) < 3 and len(stale) >= 3:  # Yahoo sometimes answers with an almost empty stub
            self._cache.put(key, stale)
            return stale
        fin = self._call(f"income statement({symbol})", lambda: t.quarterly_income_stmt)
        if fin is not None and not getattr(fin, "empty", True):
            rows = {}
            for label in ["Total Revenue", "Net Income", "Operating Income", "Diluted EPS"]:
                if label in fin.index:
                    s = fin.loc[label].dropna().sort_index()
                    rows[label] = {str(k.date()): float(v) for k, v in s.tail(8).items()}
            out["quarterly"] = rows
        elif stale.get("quarterly"):
            out["quarterly"] = stale["quarterly"]
        out["_as_of"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
        self._cache.put(key, out)
        if self._disk is not None:
            self._disk.put_json(("fund", symbol), {"_fetched": _time.time(), "data": out})
        return out

    # ---- NSE / Upstox -----------------------------------------------------
    def option_settlement(self, expiry: date) -> float | None:
        """The level NSE settled the Nifty options expiring that day at, once
        its file of the day is out (in the evening)."""
        from ..options.bhavcopy import BhavcopyArchive, settled_at
        return settled_at(BhavcopyArchive(self._cache_root or "data/cache").day(expiry), expiry)

    def option_chain(self, symbol: str = "NIFTY") -> dict | None:
        key = ("oc", symbol)
        hit = self._cache.get(key, 120)
        if hit is not None:
            return hit
        for src in [x for x in (self._upstox, self._nse) if x]:  # nse=False disables NSE
            try:
                oc = src.option_chain(symbol)
            except Exception as e:
                log.info("%s option chain failed: %s", type(src).__name__, e)
                oc = None
            if oc:
                self.option_source = oc.get("source")
                self._cache.put(key, oc)
                return oc
        return None

    def equity_atm_iv(self, symbol: str) -> dict | None:
        """At-the-money implied vol of a US stock's options from Yahoo: the
        first expiry at least 5 days out, the strike nearest the price, the
        average IV implied by the call and put mid prices."""
        import math
        from datetime import date as _date
        from .base import NYSE
        from ..options.analytics import implied_vol
        key = ("eqiv", symbol)
        hit = self._cache.get(key, 6 * 3600)
        if hit is not None:
            return hit or None
        t = self._yf.Ticker(symbol)
        exps = self._call(f"options({symbol})", lambda: t.options)
        if not exps:
            return None
        today = datetime.now(NYSE.tz).date()
        exp = next((e for e in exps if (_date.fromisoformat(e) - today).days >= 5), None)
        q = self.quote(symbol)
        if not exp or not q:
            return None
        ch = self._call(f"option_chain({symbol},{exp})", lambda: t.option_chain(exp))
        if ch is None:
            return None
        s, ty = q.price, ((_date.fromisoformat(exp) - today).days + 0.3) / 365
        ivs = []
        for kind, df in (("C", ch.calls), ("P", ch.puts)):
            if df is None or df.empty:
                continue
            for _, r in df.iloc[(df["strike"] - s).abs().argsort()[:2]].iterrows():
                bid, ask = float(r.get("bid") or 0), float(r.get("ask") or 0)
                px = (bid + ask) / 2 if bid > 0 and ask > 0 else float(r.get("lastPrice") or 0)
                iv = implied_vol(px, s, float(r["strike"]), ty, 0.04, kind) if px > 0 else None
                if iv and 0.03 < iv < 3 and math.isfinite(iv):
                    ivs.append(iv)
        out = {"iv": sum(ivs) / len(ivs), "expiry": exp, "date": today.isoformat(), "source": "yahoo"} if ivs else {}
        self._cache.put(key, out)
        return out or None

    def institutional_flows(self) -> dict | None:
        key = ("fii",)
        hit = self._cache.get(key, 1800)
        if hit is not None:
            return hit
        f = self._nse.fii_dii() if self._nse else None
        if f:
            self._cache.put(key, f)
        return f

    def company_events(self, days_ahead: int = 60) -> dict:
        """The exchange's own lists for Indian companies: next results dates and
        stocks under surveillance. A list NSE won't give is left out."""
        key = ("events", days_ahead)
        hit = self._cache.get(key, 6 * 3600)
        if hit is not None or not self._nse:
            return hit or {}
        today = datetime.now(IST).date()
        out = {"results": self._nse.results_dates(today, today + timedelta(days=days_ahead)), "surveillance": self._nse.surveillance()}
        out = {k: v for k, v in out.items() if v is not None}
        if out:
            self._cache.put(key, out)
        return out

    def filings(self, start: date, end: date) -> list[dict] | None:
        return self._nse.filings(start, end) if self._nse else None

    def status(self) -> dict:
        """Data-source health for the dashboard (no secrets)."""
        out = {"yahoo": {"paused_seconds": round(self._gate.cooling()), "rate_limit_hits": self._gate.penalties,
                         "series_cached": len(self._series)},
               "options": {"source": self.option_source,
                           "upstox": (self._upstox.last_error or "ok") if self._upstox else None}}
        if self._stream is not None:
            out["stream"] = self._stream.status()
        return out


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

    # ---- company events --------------------------------------------------
    @staticmethod
    def _span(a: date, b: date) -> str:
        return f"index=equities&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"

    def results_dates(self, start: date, end: date) -> dict[str, str] | None:
        """{symbol: ISO date} of the first board meeting in the range that is
        called to approve financial results."""
        rows = self._get(f"/api/corporate-board-meetings?{self._span(start, end)}")
        if not isinstance(rows, list):
            return None
        out: dict[str, str] = {}
        for r in rows:
            text = f"{r.get('bm_purpose') or ''} {r.get('bm_desc') or ''}".lower()
            try:
                d = datetime.strptime(str(r.get("bm_date")), "%d-%b-%Y").date()
            except ValueError:
                continue
            if re.search(RESULTS_WORDS, text) and r.get("bm_symbol") and start <= d <= end:
                out[r["bm_symbol"]] = min(out.get(r["bm_symbol"], d.isoformat()), d.isoformat())
        return out

    def surveillance(self) -> dict[str, str] | None:
        """{symbol: measure} of the stocks NSE has put under surveillance
        because of unusual price moves or weak fundamentals."""
        asm, gsm = self._get("/api/reportASM?json=true"), self._get("/api/reportGSM?json=true")
        if not isinstance(asm, dict) and not isinstance(gsm, list):
            return None
        out = {r["symbol"]: str(r.get("survDesc") or "Graded Surveillance Measure") for r in gsm or [] if isinstance(r, dict) and r.get("symbol")}
        for part in (asm or {}).values():
            for r in (part or {}).get("data", []) if isinstance(part, dict) else []:
                if r.get("symbol"):
                    out[r["symbol"]] = str(r.get("survDesc") or "Additional Surveillance Measure")
        return out

    def filings(self, start: date, end: date) -> list[dict] | None:
        """What companies told the exchange: symbol, time (IST), subject, text, link."""
        rows = self._get(f"/api/corporate-announcements?{self._span(start, end)}")
        if not isinstance(rows, list):
            return None
        out = []
        for r in rows:
            try:
                ts = datetime.strptime(str(r.get("an_dt")), "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
            except ValueError:
                continue
            if r.get("symbol"):
                out.append({"symbol": r["symbol"], "time": ts.isoformat(), "subject": (r.get("desc") or "").strip(),
                            "text": " ".join((r.get("attchmntText") or "").split())[:600], "link": r.get("attchmntFile")})
        return out
