"""Provider interface and exchange calendars (NSE and NYSE)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from typing import Callable, Protocol
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
ET = ZoneInfo("America/New_York")
MARKET_OPEN = time(9, 15)    # NSE (kept for backwards compatibility)
MARKET_CLOSE = time(15, 30)
BARS_PER_SESSION_5M = 75
# a board meeting called to approve the accounts, in the words companies use (lower case)
RESULTS_WORDS = r"financial result|quarterly result|audited result|\bresults\b"

# NSE trading holidays (equity segment). They follow the festival calendar, so
# they cannot be computed: update yearly from the NSE circular.
NSE_HOLIDAYS = {
    # 2026 (provisional; verify with NSE)
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14",
    "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20",
    "2026-11-10", "2026-11-24", "2026-12-25",
    # 2027, from NSE circular NSE/CMTR/78111 of 22 December 2026. The evening
    # Diwali session on 29 October is not counted as a session.
    "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26", "2027-04-14", "2027-04-15",
    "2027-04-19", "2027-05-17", "2027-06-16", "2027-10-29",
}


def nse_holidays_on_file(today: date) -> tuple[str, str]:
    """('ok' or 'warn', detail) for the `check` command: NSE publishes the next
    year's holidays in a December circular; until they are added here, those
    days count as sessions (forecast paths and option expiries shift)."""
    nxt = today.year + 1
    n = sum(s.startswith(str(nxt)) for s in NSE_HOLIDAYS)
    if n >= 5:
        return "ok", f"NSE holidays on file for {today.year} and {nxt}"
    status = "warn" if today.month == 12 else "ok"
    return status, (f"NSE holidays for {nxt}: {n} date{'s' if n != 1 else ''} on file. Add the rest to NSE_HOLIDAYS in "
                    "quantscreener/data/base.py once NSE's circular is out (usually mid-December)")


# One-off NYSE closures that no rule predicts (e.g. national days of mourning).
NYSE_SPECIAL_CLOSURES = {"2025-01-09"}

# QS_FAKE_NOW shifts the clock for demos/tests and keeps it ticking. A value
# without an offset is read as IST, e.g. "2026-12-03T11:00" or, for a US
# session, "2026-12-03T11:00-05:00".
_FAKE = os.environ.get("QS_FAKE_NOW")


def _fake_offset() -> timedelta:
    if not _FAKE:
        return timedelta(0)
    t = datetime.fromisoformat(_FAKE)
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return t - datetime.now(IST)


_OFFSET = _fake_offset()


def now_ist() -> datetime:
    """Current time in IST (honours QS_FAKE_NOW)."""
    return datetime.now(IST) + _OFFSET


# ---------------------------------------------------------------- holiday rules
def _easter(y: int) -> date:
    """Gregorian Easter Sunday (anonymous algorithm)."""
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(y, month, day)


def _nth_weekday(y: int, month: int, weekday: int, n: int) -> date:
    """n-th `weekday` (Mon=0) of a month; n=-1 means the last one."""
    if n > 0:
        d = date(y, month, 1)
        return d + timedelta(days=(weekday - d.weekday()) % 7 + 7 * (n - 1))
    d = (date(y, month + 1, 1) if month < 12 else date(y + 1, 1, 1)) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


@lru_cache(maxsize=64)
def nyse_holidays(y: int) -> frozenset[date]:
    hs = set()
    ny = date(y, 1, 1)
    if ny.weekday() == 6:
        hs.add(date(y, 1, 2))
    elif ny.weekday() != 5:  # a Saturday New Year's Day is not observed on Dec 31
        hs.add(ny)
    hs.add(_nth_weekday(y, 1, 0, 3))    # Martin Luther King Jr. Day
    hs.add(_nth_weekday(y, 2, 0, 3))    # Washington's Birthday
    hs.add(_easter(y) - timedelta(days=2))  # Good Friday
    hs.add(_nth_weekday(y, 5, 0, -1))   # Memorial Day
    if y >= 2022:
        hs.add(_observed(date(y, 6, 19)))  # Juneteenth
    hs.add(_observed(date(y, 7, 4)))    # Independence Day
    hs.add(_nth_weekday(y, 9, 0, 1))    # Labor Day
    hs.add(_nth_weekday(y, 11, 3, 4))   # Thanksgiving
    hs.add(_observed(date(y, 12, 25)))  # Christmas
    hs |= {date.fromisoformat(s) for s in NYSE_SPECIAL_CLOSURES if s.startswith(str(y))}
    return frozenset(hs)


def nyse_early_close(d: date) -> time | None:
    """13:00 ET half-days: day after Thanksgiving, Christmas Eve and July 3."""
    y = d.year
    if d == _nth_weekday(y, 11, 3, 4) + timedelta(days=1):
        return time(13, 0)
    if d in (date(y, 12, 24), date(y, 7, 3)) and d.weekday() < 5 and d not in nyse_holidays(y):
        return time(13, 0)
    return None


@lru_cache(maxsize=64)
def nse_holidays(y: int) -> frozenset[date]:
    return frozenset(date.fromisoformat(s) for s in NSE_HOLIDAYS if s.startswith(str(y)))


# ---------------------------------------------------------------- calendars
class Calendar:
    def __init__(self, name: str, tz: ZoneInfo, open_: time, close: time,
                 holidays: Callable[[int], frozenset[date]],
                 early_close: Callable[[date], time | None] | None = None):
        self.name, self.tz, self.open, self.close = name, tz, open_, close
        self._holidays, self._early = holidays, early_close or (lambda d: None)

    @property
    def open_minute(self) -> int:
        return self.open.hour * 60 + self.open.minute

    @property
    def session_minutes(self) -> int:
        return self.close.hour * 60 + self.close.minute - self.open_minute

    def bars_per_session(self, freq_minutes: int = 5) -> int:
        return self.session_minutes // freq_minutes

    def now(self) -> datetime:
        return now_ist().astimezone(self.tz)

    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self._holidays(d.year)

    def close_time(self, d: date) -> time:
        return self._early(d) or self.close

    def is_open(self, ts: datetime | None = None) -> bool:
        ts = (ts or self.now()).astimezone(self.tz)
        return self.is_trading_day(ts.date()) and self.open <= ts.time() <= self.close_time(ts.date())

    def next_trading_days(self, start: date, n: int, include_start: bool = False) -> list[date]:
        out: list[date] = []
        d = start if include_start else start + timedelta(days=1)
        while len(out) < n:
            if self.is_trading_day(d):
                out.append(d)
            d += timedelta(days=1)
        return out

    def previous_trading_day(self, d: date) -> date:
        d -= timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d

    def session_bar_times(self, d: date, freq_minutes: int = 5) -> pd.DatetimeIndex:
        start = datetime.combine(d, self.open, self.tz)
        end = datetime.combine(d, self.close_time(d), self.tz) - timedelta(minutes=freq_minutes)
        return pd.date_range(start, end, freq=f"{freq_minutes}min")

    def session_close(self, d: date) -> datetime:
        return datetime.combine(d, self.close_time(d), self.tz)

    def next_weekly_expiry(self, today: date, weekday: int) -> date:
        """Next weekly expiry on `weekday`; shifts to the previous trading day on holidays."""
        d = today
        while True:
            if d.weekday() == weekday:
                exp = d
                while not self.is_trading_day(exp):
                    exp -= timedelta(days=1)
                if exp >= today:
                    return exp
            d += timedelta(days=1)


NSE = Calendar("NSE", IST, MARKET_OPEN, MARKET_CLOSE, nse_holidays)
NYSE = Calendar("NYSE", ET, time(9, 30), time(16, 0), nyse_holidays, nyse_early_close)


# NSE helpers kept as module functions for the India code paths and tests.
def is_trading_day(d: date) -> bool:
    return NSE.is_trading_day(d)


def is_market_open(ts: datetime | None = None) -> bool:
    return NSE.is_open(ts)


def next_trading_days(start: date, n: int, include_start: bool = False) -> list[date]:
    return NSE.next_trading_days(start, n, include_start)


def next_weekly_expiry(today: date, weekday: int) -> date:
    return NSE.next_weekly_expiry(today, weekday)


def session_bar_times(d: date, freq_minutes: int = 5) -> pd.DatetimeIndex:
    return NSE.session_bar_times(d, freq_minutes)


@dataclass
class Quote:
    symbol: str
    price: float
    prev_close: float
    ts: datetime
    change_pct: float = 0.0
    extra: dict = field(default_factory=dict)


class MarketDataProvider(Protocol):
    name: str

    def history(self, symbol: str, interval: str = "1d", period: str = "5y") -> pd.DataFrame:
        """OHLCV frame with a tz-aware DatetimeIndex (exchange time) and lowercase columns.
        `symbol` is a Yahoo symbol: RELIANCE.NS, ^NSEI, AAPL, BRK-B, ^GSPC ..."""

    def quote(self, symbol: str) -> Quote | None: ...

    def fundamentals(self, symbol: str) -> dict: ...

    def option_chain(self, symbol: str = "NIFTY") -> dict | None:
        """{'spot', 'expiry', 'rows': [{strike, ce_oi, ce_chg_oi, ce_iv, ce_ltp, pe_...}]}"""

    def institutional_flows(self) -> dict | None:
        """FII/DII cash market net flows (INR crore)."""

    def company_events(self, days_ahead: int = 60) -> dict:
        """{"results": {symbol: next results date}, "surveillance": {symbol: measure}} from the exchange."""
        return {}

    def filings(self, start: date, end: date) -> list[dict] | None:
        """Company announcements to the exchange, or None when it can't be asked."""
        return None


def normalize_ohlcv(df: pd.DataFrame, tz: ZoneInfo | None = None) -> pd.DataFrame:
    """Lower-case OHLCV columns, sorted unique tz-aware index. Keeps the
    exchange timezone Yahoo supplies unless `tz` is given."""
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    df = df.rename(columns=str.lower)
    keep = [c for c in ["open", "high", "low", "close", "volume"] if c in df.columns]
    df = df[keep].copy()
    if "volume" not in df:
        df["volume"] = 0.0
    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC").tz_convert(tz or IST)
    elif tz is not None:
        idx = idx.tz_convert(tz)
    df.index = idx
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.dropna(subset=["close"])


def to_tz(df: pd.DataFrame, tz: ZoneInfo) -> pd.DataFrame:
    """Return df with its index in `tz` (session grouping must use exchange dates)."""
    if df.empty or getattr(df.index, "tz", None) is None:
        return df
    if str(df.index.tz) == str(tz):
        return df
    out = df.copy()
    out.index = out.index.tz_convert(tz)
    return out
