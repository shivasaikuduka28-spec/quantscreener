"""NSE's closing auction (since 7 December 2026): trading stops at 15:30, an auction sets the official
close after it, and expiring index options settle on the average from 15:00 to 15:30 instead."""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quantscreener.config import Settings
from quantscreener.data.base import IST
from quantscreener.engine import Engine
from quantscreener.markets import get_markets
from quantscreener.models.index import IndexService


def service():
    s = Settings(_env_file=None)
    svc = IndexService(None, s, get_markets(s, "IN")["IN"])
    return svc


def session(svc, d: date, start: float, n: int | None = None) -> pd.DataFrame:
    t = svc.cal.session_bar_times(d)[:n]
    c = start + np.arange(len(t), dtype=float)
    return pd.DataFrame({"open": c - 0.5, "high": c + 1, "low": c - 1, "close": c, "volume": 0.0}, index=pd.DatetimeIndex(t))


def test_finished_sessions_end_at_the_official_close(monkeypatch):
    svc = service()
    days = [date(2026, 12, d) for d in (17, 18, 21, 22, 23)]
    whole = pd.concat([session(svc, d, 25000.0) for d in days[:4]] + [session(svc, days[4], 25000.0, 40)])
    ends = [whole[whole.index.date == d].index[-1] for d in days]
    official = pd.Series([25074.0 + 38.45, 25074.0 - 40.0, 27000.0, 25090.0, 25020.0], pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in days]))
    monkeypatch.setattr(svc.cal, "now", lambda: datetime(2026, 12, 23, 12, 40, tzinfo=IST))
    out = svc.to_official_close(whole, official)
    assert out.loc[ends[0], "close"] == out.loc[ends[0], "high"] == 25112.45 and out.loc[ends[0], "low"] == 25073.0
    assert out.loc[ends[1], "close"] == out.loc[ends[1], "low"] == 25034.0
    assert out.loc[ends[2], "close"] == 25074.0        # 8% away is a bad row, not an auction
    assert out.loc[ends[3], "close"] == 25090.0
    assert out.loc[ends[4], "close"] == 25039.0        # the session that is still running keeps its last price
    rest = whole.index.difference([ends[0], ends[1], ends[3]])
    pd.testing.assert_frame_equal(out.loc[rest], whole.loc[rest])
    assert whole.loc[ends[0], "close"] == 25074.0      # the provider's own frame is left alone
    # a session whose last bars are missing has no last bar to correct
    cut = whole.drop(ends[1])
    pd.testing.assert_frame_equal(svc.to_official_close(cut, official.iloc[[1]]), cut)
    assert svc.to_official_close(whole.iloc[:0], official).empty


def test_in_the_last_bar_today_s_close_never_holds_the_overnight_gap(tmp_path, monkeypatch):
    """At 15:27 nothing is left of the session but the end of its last bar and the auction. The forecast
    took the next bar on the list for today's close: tomorrow's first, with the whole night in it."""
    eng = Engine(settings=Settings(_env_file=None, synthetic=True, db_path=str(tmp_path / "c.db"), cache_dir=str(tmp_path)), markets="IN")
    svc = eng.desks["IN"].index
    bars, vix = svc._intraday_inputs()
    rng = np.random.default_rng(7)
    # quiet sessions, violent nights, and an auction that moves the close by 0.16% after the last trade
    days = pd.Series(bars.index.date)
    first, last = ~days.duplicated().to_numpy(), ~days.duplicated(keep="last").to_numpy()
    r = rng.normal(0, 0.0004, len(bars)) + first * rng.normal(0, 0.015, len(bars)) + last * rng.normal(0, 0.0016, len(bars))
    c = 25000 * np.exp(np.cumsum(r))
    bars = bars.assign(close=c, open=c, high=c * 1.0002, low=c * 0.9998)
    today = [d for d, k in days.value_counts().items() if k == svc.session_bars]
    today = max(today)
    bars = bars[bars.index.date <= today]
    idx, dvix, cues = svc._daily_inputs()
    inputs = {"daily": (idx[idx.index.date < today], dvix, cues), "intraday": (bars, vix)}
    monkeypatch.setattr(svc.cal, "is_open", lambda ts=None: True)

    def width(hour, minute, n):
        monkeypatch.setattr(svc.cal, "now", lambda: datetime(today.year, today.month, today.day, hour, minute, tzinfo=IST))
        part = {**inputs, "intraday": (bars[: len(bars) - n], vix)}
        p = svc.forecast(inputs=part)["daily"]["path"]
        assert p[0]["date"] == today.isoformat() and p[0]["label"] == "today"
        return np.log(p[0]["q95"] / p[0]["q05"]), np.log(p[1]["q95"] / p[1]["q05"])
    end, tomorrow = width(15, 27, 0)
    before, _ = width(15, 22, 1)
    noon, _ = width(12, 32, 35)
    assert end == pytest.approx(before, rel=0.6) and end < 0.012 < tomorrow   # a last bar's move, not a night's (about 5%)
    assert end > 4 * 0.0004 and noon >= before                                # but the auction is in it


def test_option_trades_settle_where_nse_settled_them(tmp_path, monkeypatch):
    """The live desk settled its first three expiries at the official close. Since 7 December NSE uses the
    average from 15:00 to 15:30: 25,426.75 on 22 December, when the official close was 25,465.20."""
    days = pd.bdate_range("2026-12-01", "2026-12-24", tz=IST)
    close = pd.Series(25900.0, days)
    close[pd.Timestamp("2026-12-22", tz=IST)] = 25465.20
    levels, asked = {}, []

    class P:
        name = "stub"

        def history(self, sym, interval="1d", period="1y"):
            if interval == "1d":
                return pd.DataFrame({k: close for k in ("open", "high", "low", "close")}).assign(volume=1.0)
            t = pd.date_range("2026-12-22 14:30", periods=12, freq="5min", tz=IST)
            px = np.r_[np.full(6, 25300.0), np.full(6, 25427.0)]
            return pd.DataFrame({"open": px, "high": px + 3, "low": px - 3, "close": px, "volume": 0.0}, index=t)

        def option_settlement(self, exp):
            asked.append(exp)
            return levels.get(exp)

    d = Engine(settings=Settings(_env_file=None, db_path=str(tmp_path / "s.db")), provider=P(), markets="IN").desks["IN"]
    clock = {}
    monkeypatch.setattr(d.cal, "now", lambda: clock["now"])
    at = lambda day, hour, minute=0: clock.update(now=datetime(2026, 12, day, hour, minute, tzinfo=IST))
    call = [{"type": "C", "strike": 25400.0, "side": "BUY", "premium": 30.0, "fill": 30.5}]
    for entry, exp in (("2026-12-14", "2026-12-15"), ("2026-12-21", "2026-12-22"), ("2026-12-18", "2026-12-22")):
        d.store.open_option_trade("IN", "NIFTY", entry + "T11:00", entry, exp, "Long call (ATM)", "bullish", call, 65, 25400.0, 30.5 * 65, 500.0, 0.5, -2000.0, 60.0)
    record = lambda: {(r["entry_date"], r["expiry"]): r for r in d.store.option_trade_record("IN")["closed"]}
    # the evening of the expiry: NSE's file isn't out yet, so nothing is settled on a guess
    levels[date(2026, 12, 15)] = 25919.80
    at(22, 16, 30)
    d._score_option_trades()
    assert {k[1]: r["settle"] for k, r in record().items()} == {"2026-12-15": 25919.80}
    assert asked == [date(2026, 12, 22), date(2026, 12, 15)] or asked == [date(2026, 12, 15), date(2026, 12, 22)]  # once an expiry, not once a trade
    # still missing the next morning: the same average from our own bars
    at(23, 8, 15)
    d._score_option_trades()
    got = record()
    assert got[("2026-12-21", "2026-12-22")]["settle"] == pytest.approx(25427.0)
    # NSE's own figure replaces it when it arrives, in every trade of that expiry
    levels[date(2026, 12, 22)] = 25426.75
    d._score_option_trades()
    got = record()
    for entry in ("2026-12-21", "2026-12-18"):
        r = got[(entry, "2026-12-22")]
        assert r["settle"] == 25426.75 and r["pnl"] == pytest.approx((26.75 - 30.5) * 65 - 60) and r["outcome"] == "loss"
    # a record from before this fix, settled at the official close: a win that never was
    old = got[("2026-12-21", "2026-12-22")]
    d.store.close_option_trade(old["id"], "2026-12-22", 25465.20, (65.2 - 30.5) * 65 - 60, "win")
    asked.clear()
    d._score_option_trades()
    again = record()[("2026-12-21", "2026-12-22")]
    assert again["settle"] == 25426.75 and again["outcome"] == "loss" and not asked  # known by now: NSE isn't asked again
    assert d.store.option_trade_record("IN")["summary"]["win_rate"] == pytest.approx(1 / 3)


def test_a_forecast_of_today_s_close_waits_for_the_official_one(tmp_path, monkeypatch):
    day = pd.Timestamp("2026-12-22", tz=IST)
    state = {"close": 25427.0}

    class P:
        name = "stub"

        def history(self, sym, interval="1d", period="1y"):
            t = pd.DatetimeIndex([day]) if interval == "1d" else pd.date_range("2026-12-22 15:20", periods=2, freq="5min", tz=IST)
            px = [state["close"]] if interval == "1d" else [25420.0, 25427.0]
            return pd.DataFrame({"open": px, "high": px, "low": px, "close": px, "volume": 0.0}, index=t)

    d = Engine(settings=Settings(_env_file=None, db_path=str(tmp_path / "p.db")), provider=P(), markets="IN").desks["IN"]
    sym = d.m.index_symbol
    q = dict(q05=25300.0, q25=25400.0, q50=25450.0, q75=25500.0, q95=25600.0)
    for horizon, minute in (("daily", 30), ("intraday_12bars", 25), ("intraday_12bars", 20)):
        d.store.log_prediction("2026-12-22T14:00:00+05:30", datetime(2026, 12, 22, 15, minute, tzinfo=IST).isoformat(), sym, horizon, 25400.0, q, 0.5)
    actual = lambda: {r["target"][11:16]: r["realised"] for r in d.store._query("SELECT target, realised FROM predictions")}
    monkeypatch.setattr(d.cal, "now", lambda: datetime(2026, 12, 22, 15, 41, tzinfo=IST))
    d._score_predictions()
    assert actual() == {"15:30": None, "15:25": None, "15:20": 25420.0}       # trading is over, the auction's result isn't in yet
    state["close"] = 25465.20
    monkeypatch.setattr(d.cal, "now", lambda: datetime(2026, 12, 22, 15, 41, tzinfo=IST) + timedelta(minutes=40))
    d._score_predictions()
    assert actual() == {"15:30": 25465.20, "15:25": 25465.20, "15:20": 25420.0}
