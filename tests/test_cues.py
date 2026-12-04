"""Overseas cues may only feed a forecast once they are known: row T uses the
cue's move up to the last session that closed before the market's next open."""
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from quantscreener.data.base import NSE, NYSE
from quantscreener.features import cue_known_at, daily_features


def _bars(cal, start: str, n: int) -> pd.DataFrame:
    days = cal.next_trading_days(pd.Timestamp(start).date(), n, include_start=True)
    idx = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(cal.tz) for d in days])
    c = 100 * np.exp(np.cumsum(np.full(n, 0.001)))
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1.0}, index=idx)


def _cue(tz: str, start: str, n: int, seed: int) -> pd.Series:
    days = pd.bdate_range(start, periods=n)
    rng = np.random.default_rng(seed)
    return pd.Series(100 * np.exp(np.cumsum(rng.normal(0, 0.01, n))), index=days.tz_localize(ZoneInfo(tz)))


def _cutoffs(cal, index):
    return [pd.Timestamp(datetime.combine(cal.next_trading_days(d, 1)[0], cal.open, cal.tz)) for d in index.date]


def _expected(cue: pd.Series, close: time, at) -> np.ndarray:
    """Brute force: the cue's log move between consecutive cutoffs, counting a
    session once its close (local `close` time) has passed."""
    known = [(pd.Timestamp(datetime.combine(d.date(), close, d.tz)), v) for d, v in cue.items()]
    lv = []
    for c in at:
        seen = [v for t, v in known if t <= c]
        lv.append(seen[-1] if seen else np.nan)
    return np.r_[np.nan, np.diff(np.log(lv))]


def test_india_rows_use_cues_known_before_the_next_open():
    nifty = _bars(NSE, "2026-11-02", 25)  # spans the Diwali and Guru Nanak Jayanti holidays
    spx = _cue("America/New_York", "2026-10-26", 40, 1)
    nik = _cue("Asia/Tokyo", "2026-10-26", 40, 2)
    cuts = _cutoffs(NSE, nifty.index)
    f = daily_features(nifty, None, {"S&P 500": cue_known_at(spx, "^GSPC"), "Nikkei": cue_known_at(nik, "^N225")}, cuts)
    assert np.allclose(f["cue_sp500"], _expected(spx, time(16, 0), cuts), equal_nan=True)
    assert np.allclose(f["cue_nikkei"], _expected(nik, time(15, 30), cuts), equal_nan=True)
    # an ordinary week: Thursday 5 Nov gets that night's US session (it ends at 02:30 IST on
    # Friday, before India opens) and the Nikkei session of the same day, never Friday's Nikkei
    i = list(nifty.index.date).index(pd.Timestamp("2026-11-05").date())
    d, prev = pd.Timestamp("2026-11-05").date(), pd.Timestamp("2026-11-04").date()
    assert np.isclose(f["cue_sp500"].iloc[i], np.log(spx[spx.index.date == d].iloc[0] / spx[spx.index.date == prev].iloc[0]))
    assert np.isclose(f["cue_nikkei"].iloc[i], np.log(nik[nik.index.date == d].iloc[0] / nik[nik.index.date == prev].iloc[0]))


def test_no_row_moves_when_a_later_cue_session_changes():
    """The bug this guards against: Europe's and Japan's closes were matched to
    the previous US/Indian date, so the DAX close (two hours into the US
    session) fed the forecast of that very session."""
    for cal, sym, tz in ((NYSE, "^GDAXI", "Europe/Berlin"), (NYSE, "^N225", "Asia/Tokyo"),
                         (NSE, "^N225", "Asia/Tokyo"), (NSE, "^GSPC", "America/New_York")):
        bars = _bars(cal, "2026-11-02", 20)
        cue = _cue(tz, "2026-10-26", 40, 3)
        cuts = _cutoffs(cal, bars.index)
        base = daily_features(bars, None, {"X": cue_known_at(cue, sym)}, cuts)["cue_x"]
        for i in range(2, 19):
            later = cue.index[cue.index > cuts[i]]  # sessions that had not even started by the cutoff
            nxt = cue.index[(cue.index.date > cuts[i].date()) | ((cue.index.date == cuts[i].date()) & (cue.index <= cuts[i]))]
            for d in {later.min() if len(later) else None, nxt.min() if len(nxt) else None} - {None}:
                bumped = cue.copy()
                bumped[bumped.index == d] *= 1.05
                again = daily_features(bars, None, {"X": cue_known_at(bumped, sym)}, cuts)["cue_x"]
                close = datetime.combine(d.date(), time(*map(int, {"^GDAXI": "17:30", "^N225": "15:30",
                                                                   "^GSPC": "16:00"}[sym].split(":"))), d.tz)
                if pd.Timestamp(close) > cuts[i]:  # that session closes after row i's cutoff
                    assert np.allclose(again.iloc[: i + 1], base.iloc[: i + 1], equal_nan=True), (sym, cal.name, i, d)


def test_without_cutoffs_only_moves_known_before_the_day_count():
    nifty = _bars(NSE, "2026-11-02", 15)
    spx = _cue("America/New_York", "2026-10-26", 30, 4)
    f = daily_features(nifty, None, {"S&P 500": cue_known_at(spx, "^GSPC")})
    assert np.allclose(f["cue_sp500"], _expected(spx, time(16, 0), list(nifty.index)), equal_nan=True)
