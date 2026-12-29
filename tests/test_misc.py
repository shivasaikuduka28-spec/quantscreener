from datetime import date, datetime

import pytest

from quantscreener.data.base import is_trading_day, next_trading_days, next_weekly_expiry
from quantscreener.news.engine import is_relevant, lexicon_sentiment, match_symbols
from quantscreener.storage import Store


def test_weekly_expiry_is_tuesday_and_shifts_for_holidays():
    assert next_weekly_expiry(date(2026, 12, 3), 1) == date(2026, 12, 8)  # Thu -> next Tue
    assert next_weekly_expiry(date(2026, 12, 8), 1) == date(2026, 12, 8)  # expiry day itself
    # 2026-11-24 is listed as a holiday (Tue) -> expiry moves to Mon 23rd
    assert next_weekly_expiry(date(2026, 11, 20), 1) == date(2026, 11, 23)


def test_trading_calendar():
    assert not is_trading_day(date(2026, 12, 5))  # Saturday
    assert not is_trading_day(date(2026, 12, 25))  # holiday
    assert next_trading_days(date(2026, 12, 24), 2) == [date(2026, 12, 28), date(2026, 12, 29)]


def test_lexicon_directions():
    cases = {
        "Infosys Q3 profit rises 12%, beats estimates": 1, "Tata Steel shares tumble after weak China demand": -1,
        "Crude oil falls on easing supply worries": 1, "Crude oil jumps 4% on Middle East tensions": -1,
        "RBI cuts repo rate by 25 bps": 1, "India VIX surges 8% ahead of Fed meeting": -1,
        "FIIs sell Rs 3,000 crore worth of shares": -1, "L&T bags large order worth Rs 2,000 crore": 1,
        "Rupee slips to record low against dollar": -1,
    }
    for text, sign in cases.items():
        assert lexicon_sentiment(text) * sign > 0.1, text


def test_symbol_matching():
    assert "RELIANCE" in match_symbols("Reliance Industries shares rise")
    assert "TMPV" in match_symbols("Tata Motors launches new EV")
    assert match_symbols("Nifty ends flat") == []
    assert "ITC" not in match_symbols("Mitchell Starc stars")  # no partial-word matches


def test_track_record_scoring(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    q = {"q05": 95, "q25": 99, "q50": 100, "q75": 101, "q95": 105}
    st.log_prediction("2026-12-01T10:00", "2026-12-01T15:30", "^NSEI", "daily", 100.0, q, 0.6)
    st.log_prediction("2026-12-01T10:05", "2026-12-01T15:30", "^NSEI", "daily", 100.0, q, 0.6)  # same hour: deduped
    pend = st.pending_predictions("2026-12-02")
    assert len(pend) == 1
    st.score_prediction(pend[0]["id"], 102.0)
    tr = st.track_record()["daily"]
    assert tr["n"] == 1 and tr["direction_hit_rate"] == 1.0 and tr["band50_coverage"] == 0.0 and tr["band90_coverage"] == 1.0
    # four more forecasts through the day end on the same close: one outcome, not five
    for h in range(11, 15):
        st.log_prediction(f"2026-12-01T{h}:00", "2026-12-01T15:30", "^NSEI", "daily", 100.0, q, 0.6)
    for r in st.pending_predictions("2026-12-02"):
        st.score_prediction(r["id"], 102.0)
    tr = st.track_record()["daily"]
    assert tr["n"] == 5 and tr["days"] == 1


def test_nyse_calendar_holidays_half_days_and_dst():
    from datetime import datetime, time

    from quantscreener.data.base import ET, NYSE, nyse_holidays

    assert sorted(d.isoformat() for d in nyse_holidays(2026)) == [
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03",
        "2026-09-07", "2026-11-26", "2026-12-25"]
    assert date(2027, 3, 26) in nyse_holidays(2027)          # Good Friday from the Easter rule
    assert date(2027, 6, 18) in nyse_holidays(2027)          # Juneteenth on a Saturday -> Friday
    assert NYSE.is_trading_day(date(2027, 12, 31))           # Saturday New Year's Day is not observed
    # half-day after Thanksgiving: 13:00 close, 42 five-minute bars instead of 78
    assert NYSE.close_time(date(2026, 11, 27)) == time(13, 0)
    assert len(NYSE.session_bar_times(date(2026, 11, 27))) == 42 and len(NYSE.session_bar_times(date(2026, 12, 1))) == 78
    assert not NYSE.is_open(datetime(2026, 11, 27, 13, 30, tzinfo=ET))
    # the 09:30 ET open is 13:30 UTC in summer and 14:30 UTC in winter
    assert NYSE.session_bar_times(date(2026, 7, 1))[0].tz_convert("UTC").hour == 13
    assert NYSE.session_bar_times(date(2026, 12, 1))[0].tz_convert("UTC").hour == 14
    assert NYSE.next_trading_days(date(2026, 11, 25), 2) == [date(2026, 11, 27), date(2026, 11, 30)]
    assert NYSE.is_open(datetime(2026, 12, 3, 15, 59, tzinfo=ET)) and not NYSE.is_open(datetime(2026, 12, 3, 16, 1, tzinfo=ET))


def test_us_news_rules_and_tickers():
    assert lexicon_sentiment("Apple cuts revenue guidance, stock slides", "US") < -0.3
    assert lexicon_sentiment("Microsoft raises full-year outlook", "US") > 0.3
    # rising oil hurts India (an importer) much more than the S&P 500
    t = "Oil prices rise on supply worries"
    assert lexicon_sentiment(t, "IN") < -0.3 and abs(lexicon_sentiment(t, "US")) < 0.25
    assert set(match_symbols("Shares of $NVDA and (NASDAQ: AMD) rally; NYSE:KO flat", "US")) == {"NVDA", "AMD", "KO"}
    assert set(match_symbols("Nvidia and Berkshire lead; META, TSLA lag", "US")) == {"NVDA", "BRK-B", "META", "TSLA"}
    assert match_symbols("Now is the time to buy LOW and sell high", "US") == []
    assert match_symbols("A meta-analysis of start-ups", "US") == []
    assert match_symbols("Student visa rules tighten", "US") == []


@pytest.mark.parametrize("market,title,keep", [
    ("IN", "Sensex ends 429 points higher, Nifty nears 25,700", True),
    ("IN", "RBI's 50 bps rate hike: how it hits lenders and borrowers", True),
    ("IN", "Tata Motors launches a new Nexon EV variant", True),  # a universe stock, no market word
    ("IN", "Box office collection day 5: film crosses 500 crore worldwide", False),
    ("IN", "Bigg Boss 19: contestant evicted in double elimination", False),
    ("US", "Nasdaq futures slide 2.1% as AI doubts return", True),
    ("US", "Apple unveils a new iPhone design", True),
    ("US", "Taylor Swift announces new album release date", False),
    ("US", "The best Black Friday deals on headphones", False),
])
def test_off_topic_headlines_are_dropped(market, title, keep):
    assert is_relevant(title, match_symbols(title, market), market) is keep


def test_compute_queue_runs_urgent_work_inside_long_jobs():
    """All model fits share one thread (see compute.py). A long background job
    yields at COMPUTE.service() to queued work that is more urgent, most urgent
    first; nested calls run inline; errors reach the caller."""
    import threading

    from quantscreener.compute import BACKGROUND, INTERACTIVE, REFRESH, Compute

    c, order, go = Compute(), [], threading.Event()

    def backtest():
        order.append("backtest")
        go.wait(5)
        for i in range(2):
            c.service()
            order.append(f"backtest-{i}")
        return threading.current_thread().name

    def job(name):
        order.append(name)
        assert c.run(lambda: "inline", priority=BACKGROUND) == "inline"  # re-entrant, no deadlock
        return name

    bt = c.submit(backtest, priority=BACKGROUND)
    while not order:  # wait until the backtest is running
        go.wait(0.01)
    other = c.submit(job, "US refresh", priority=REFRESH + 0.5)
    first = c.submit(job, "IN refresh", priority=REFRESH)
    page = c.submit(job, "stock page", priority=INTERACTIVE)
    go.set()
    assert bt.result(10) == "compute" and page.result(10) == "stock page"
    assert first.result(10) and other.result(10)
    assert order == ["backtest", "stock page", "IN refresh", "US refresh", "backtest-0", "backtest-1"]
    with pytest.raises(ZeroDivisionError):
        c.run(lambda: 1 / 0)


def test_password_protects_everything_but_health():
    import base64

    from fastapi.testclient import TestClient

    from quantscreener.api import create_app
    from quantscreener.config import Settings
    from quantscreener.engine import Engine

    eng = Engine(settings=Settings(app_password="s3cret pass"), markets="IN")
    with TestClient(create_app(eng, start_loop=False)) as c:
        assert c.get("/api/health").json() == {"ok": True, "ready": {"IN": False}}
        r = c.get("/")
        assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Basic")
        assert c.get("/api/markets").status_code == 401
        good = base64.b64encode(b"admin:s3cret pass").decode()
        bad = base64.b64encode(b"admin:wrong").decode()
        assert c.get("/api/markets", headers={"Authorization": f"Basic {bad}"}).status_code == 401
        assert c.get("/api/markets", headers={"Authorization": "Basic %%%"}).status_code == 401
        assert c.get("/api/markets", headers={"Authorization": f"Basic {good}"}).status_code == 200
        assert c.get("/", headers={"Authorization": f"Basic {good}"}).status_code == 200


def test_paper_trades_from_before_the_ranking(tmp_path, monkeypatch):
    """Signals with a target and a stop open once per stock, close at the target, the stop (assumed first
    when a day touches both) or the time limit, net of costs, versus the index."""
    import pandas as pd

    from quantscreener.config import Settings
    from quantscreener.data.base import IST
    from quantscreener.engine import Engine

    days = pd.bdate_range("2026-11-02", periods=20).tz_localize(IST)

    def bars(highs, lows, closes):
        n = len(days)
        pad = lambda xs: (list(xs) + [xs[-1]] * n)[:n]
        h, l, c = pad(highs), pad(lows), pad(closes)
        return pd.DataFrame({"open": c, "high": h, "low": l, "close": c, "volume": [1.0] * n}, index=days)

    hist = {
        # day 0 entry 100; day 3 trades through the 110 target
        "UP.NS": bars([100, 101, 104, 111], [99, 99, 100, 103], [100, 101, 103, 109]),
        # day 2 touches both the stop (95) and the target (110): the stop is assumed
        "BOTH.NS": bars([100, 101, 112], [99, 99, 94], [100, 100, 100]),
        # never reaches either: closes on its due date (day 10) at 103
        "FLAT.NS": bars([100] + [104] * 19, [100] + [97] * 19, [100] * 10 + [103] * 10),
        "^NSEI": bars([200] * 20, [200] * 20, [200, 201, 202, 202, 203, 203, 204, 204, 205, 205, 206] + [206] * 9),
    }

    class P:
        name = "stub"
        def history(self, sym, interval="1d", period="1y"):
            return hist[sym]

    eng = Engine(settings=Settings(db_path=str(tmp_path / "s.db")), provider=P(), markets="IN")
    d = eng.desks["IN"]
    # well after every due date, market closed (the calendar is shared: patch, don't assign)
    monkeypatch.setattr(d.cal, "now", lambda: days[19].to_pydatetime().replace(hour=18))
    monkeypatch.setattr(d.cal, "is_open", lambda ts=None: False)
    st = d.store
    for sym in ("UP", "BOTH", "FLAT"):
        assert st.open_signal("IN", sym, "Buy candidate", 70, "2026-11-02T10:00", days[0].date().isoformat(), 100.0,
                              110.0, 95.0, days[10].date().isoformat(), "^NSEI", 200.0, 0.002)
    assert not st.open_signal("IN", "UP", "Buy candidate", 71, "2026-11-02T11:00", days[0].date().isoformat(), 100.0,
                              110.0, 95.0, days[10].date().isoformat(), "^NSEI", 200.0, 0.002)  # one at a time
    d._score_signals()
    rec = st.signal_record("IN")
    by = {r["symbol"]: r for r in rec["closed"]}
    assert by["UP"]["outcome"] == "target" and by["UP"]["exit"] == 110.0 and by["UP"]["exit_date"] == days[3].date().isoformat()
    assert by["BOTH"]["outcome"] == "stop" and by["BOTH"]["exit"] == 95.0
    assert by["FLAT"]["outcome"] == "time" and by["FLAT"]["exit"] == 103.0
    assert abs(by["UP"]["ret"] - (0.10 - 0.002)) < 1e-12
    assert abs(by["UP"]["index_ret"] - (202 / 200 - 1)) < 1e-12  # index over the same days
    sm = rec["old"]
    assert sm["closed"] == 3 and sm["open"] == 0 and abs(sm["win_rate"] - 2 / 3) < 1e-12
    assert abs(sm["hit_target"] - 1 / 3) < 1e-12 and abs(sm["stopped_out"] - 1 / 3) < 1e-12
    assert rec["summary"] == {"closed": 0, "open": 0}  # the ranking's record is its own


def test_a_signal_ends_with_the_close_of_its_last_day(tmp_path, monkeypatch):
    """On 28 December 2026 eight signals were closed at 09:10, at the price of that morning's auction: the market
    was shut, so the day passed for finished. Others had been closed at 15:30, before the closing auction."""
    import sqlite3

    import pandas as pd

    from quantscreener.config import Settings
    from quantscreener.data.base import IST
    from quantscreener.engine import Engine
    from quantscreener.storage import Store

    day = lambda d: pd.Timestamp(f"2026-12-{d}", tz=IST)
    days = pd.DatetimeIndex([day(d) for d in (22, 23, 24, 28)])
    px = {"A.NS": [100.0, 101, 102, 104], "GONE.NS": [100.0, 101, 98, 99], "B.NS": [100.0, 106, 107, 108], "^NSEI": [200.0, 201, 202, 203]}
    halted = {"GONE.NS": day(24)}  # no trading on the last day of its plan
    seen = {}

    class P:
        name = "stub"

        def history(self, sym, interval="1d", period="1y"):
            c = pd.Series(px[sym], days)
            c = c[(c.index <= seen["day"]) & (c.index != halted.get(sym))]
            if "last" in seen and c.index[-1] == seen["day"]:
                c.iloc[-1] = seen["last"]
            return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1.0})

    path = str(tmp_path / "s.db")
    d = Engine(settings=Settings(db_path=path), provider=P(), markets="IN").desks["IN"]
    clock = {}
    monkeypatch.setattr(d.cal, "now", lambda: clock["now"])

    def at(dd, h, m, last=None):
        clock["now"] = datetime(2026, 12, dd, h, m, tzinfo=IST)
        seen.clear()
        seen.update({"day": day(dd)} | ({"last": last} if last else {}))
        d._score_signals()
        return {r["symbol"]: (r["outcome"], r["exit_date"], r["exit"], r["index_exit"]) for r in d.store.signal_record("IN")["closed"]}
    new = lambda sym, due: d.store.open_signal("IN", sym, "Buy candidate", 70, "2026-12-22T10:00", "2026-12-22", 100.0, 110.0, 90.0, due, "^NSEI", 200.0, 0.0)
    new("A", "2026-12-28"), new("GONE", "2026-12-24")
    assert at(24, 16, 30) == {}                       # GONE hasn't traded: its bar may still be on its way
    assert at(28, 9, 7, last=103.0) == {"GONE": ("time", "2026-12-23", 101.0, 201.0)}  # no: the last price there was. A's auction is no session
    assert set(at(28, 12, 0, last=105.0)) == {"GONE"}
    assert set(at(28, 15, 35, last=105.0)) == {"GONE"}  # the closing auction is on
    assert at(28, 16, 20)["A"] == ("time", "2026-12-28", 104.0, 203.0)

    # what was closed too early is opened again, once, and ends where it should have
    new("B", "2026-12-23")
    d.store.open_signal("IN", "R", "Good results", 60, "2026-09-22T10:00", "2026-09-22", 100.0, None, None, "2026-12-23", "^NSEI", 200.0, 0.0)
    by = {r["symbol"]: r["id"] for r in d.store.open_signals("IN")}
    d.store.close_signal(by["B"], "2026-12-23", 105.5, 200.7, "time")
    d.store.close_signal(by["R"], "2026-12-23", 120.0, 201.0, "time")
    with sqlite3.connect(path) as con:
        con.execute("PRAGMA user_version = 0")        # a database from before the fix
    d.store = Store(path)
    assert {r["symbol"] for r in d.store.open_signals("IN")} == {"A", "GONE", "B"}
    got = at(28, 16, 30)
    assert got["B"] == ("time", "2026-12-23", 106.0, 201.0) and got["A"][2] == 104.0 and got["R"][2] == 120.0
    assert Store(path).open_signals("IN") == []


def test_a_missing_session_is_filled_from_the_exchange_s_file(tmp_path, monkeypatch):
    """Without yesterday's bar a day's change spans two days, and a stop hit yesterday goes unseen."""
    import numpy as np
    import pandas as pd

    from quantscreener.config import Settings
    from quantscreener.data.base import IST, NSE
    from quantscreener.data.nse_equity import EquityArchive
    from quantscreener.engine import Engine
    from quantscreener.equity.screener import snapshot

    days = pd.DatetimeIndex([pd.Timestamp(d, tz=IST) for d in NSE.next_trading_days(date(2025, 9, 1), 400) if d <= date(2026, 12, 29)])
    lost, whole = pd.Timestamp("2026-12-28", tz=IST), pd.Series(100.0, days)
    whole.iloc[-1] = 97.0
    path = lambda c: pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0})
    full = {"SBIN.NS": path(whole), "PNB.NS": path(whole).drop(lost), "TCS.NS": path(whole / 2).drop(lost), "ITC.NS": path(whole).drop(lost), "^NSEI": path(whole * 200)}
    clock = {}

    class P:
        name = "stub"

        def history(self, sym, interval="1d", period="1y"):
            return full[sym][full[sym].index <= clock["now"]]

        def fundamentals(self, sym):
            return {}

    d = Engine(settings=Settings(db_path=str(tmp_path / "s.db"), cache_dir=str(tmp_path), nse_history_dir=str(tmp_path / "nse"), universe="SBIN,PNB,TCS,ITC"),
               provider=P(), markets="IN").desks["IN"]
    monkeypatch.setattr(d.cal, "now", lambda ts=None: clock["now"])
    for sym in ("PNB", "SBIN"):
        d.store.open_signal("IN", sym, "Buy candidate", 70, "2026-12-22T10:00", "2026-12-22", 100.0, 110.0, 95.0, "2027-01-06", "^NSEI", 20000.0, 0.0)

    def at(dd, h):
        clock["now"] = datetime(2026, 12, dd, h, 45, tzinfo=IST)
        prices = d.screener.load()[0]
        d.screener._prices = prices
        d._score_signals()
        return prices, {r["symbol"]: (r["outcome"], r["exit_date"], r["exit"]) for r in d.store.signal_record("IN")["closed"]}
    prices, closed = at(29, 9)
    assert all(lost not in prices[s].index for s in ("PNB", "TCS", "ITC")) and closed == {}  # no file yet

    # as traded: PNB fell through its stop and came back; TCS has been split 1:2 since; ITC did not trade
    row = lambda sym, prev, o, hi, lo, c: {"symbol": sym, "series": "EQ", "prev": prev, "open": o, "high": hi, "low": lo, "close": c, "volume": 10.0, "value": 1e3, "trades": 5.0, "delivery": 50.0}
    EquityArchive(tmp_path / "nse")._save(2026, {"days": {lost.date(): pd.DataFrame([row("PNB", 100.0, 98.0, 99.0, 92.0, 96.0), row("TCS", 100.0, 100.0, 101.0, 99.0, 100.0)])}, "closed": set()})
    prices, closed = at(29, 9)
    bar = prices["PNB"].loc[lost]
    assert [bar[c] for c in ("open", "high", "low", "close", "volume")] == [98.0, 99.0, 92.0, 96.0, 10.0] and prices["PNB"].index.is_monotonic_increasing
    assert np.isclose(snapshot(prices["PNB"], prices["SBIN"]["close"])["day_ret"], 97 / 96 - 1)  # not 97 / 100
    assert lost not in prices["TCS"].index and lost not in prices["ITC"].index                    # its prices don't join up; no trading
    assert closed == {"PNB": ("stop", "2026-12-28", 95.0)}


def test_signals_of_the_ranking_are_bought_and_sold_as_tested(tmp_path, monkeypatch):
    """On the buy list at one close, bought at the next open; sold at the open
    after the weekly review that dropped it. A results trade ends after 63 sessions."""
    import pandas as pd

    from quantscreener.book import log_review
    from quantscreener.config import Settings
    from quantscreener.data.base import IST, NSE
    from quantscreener.engine import Engine

    days = NSE.next_trading_days(date(2026, 8, 3), 80, include_start=True)  # Monday 3 August
    ix = pd.DatetimeIndex([datetime(d.year, d.month, d.day, tzinfo=IST) for d in days])
    path = lambda a, step: pd.DataFrame({"open": [a + step * i for i in range(80)], "high": 1e6, "low": 1.0, "close": [a + step * i + .5 for i in range(80)], "volume": 1.0}, index=ix)
    full = {"A.NS": path(100, 1), "R.NS": path(200, 1), "H.NS": path(50, 1), "^NSEI": path(20000, 10)}
    clock = {}

    class P:
        name = "stub"

        def history(self, sym, interval="1d", period="1y"):
            df = full[sym]
            return df[df.index.date <= clock["now"].date()]

    eng = Engine(settings=Settings(db_path=str(tmp_path / "s.db"), cache_dir=str(tmp_path)), provider=P(), markets="IN")
    d = eng.desks["IN"]
    monkeypatch.setattr(d.cal, "now", lambda ts=None: clock["now"])
    ranking = lambda t, a=95.0: {"as_of": days[t].isoformat(), "rows": {"A": {"rank": a}, "R": {"rank": 60.0}, "H": {"rank": 80.0}}}

    def at(t, hour, a=95.0, seen=None):
        """A refresh on session t, seeing the ranking of session `seen`."""
        clock["now"] = datetime(days[t].year, days[t].month, days[t].day, hour, 0, tzinfo=IST)
        rec = ranking(t - 1 if seen is None else seen, a)
        d.screener._prices = {s: P().history(s + ".NS") for s in "ARH"}
        rows = [{"symbol": "A", "signal": "Buy list" if a > 90 else "Neutral", "score": a}, {"symbol": "R", "signal": "Neutral", "score": 60.0, "good_results": t == 1},
                {"symbol": "H", "signal": "Hold", "score": 80.0}]
        d.screener.last = {"ranking": rec, "rows": rows}
        d._reviews = log_review(d.store, d.m, rec, clock["now"])
        d._log_signals()
        d._score_signals()
        return {r["symbol"]: r for r in d.store.open_signals("IN")}
    assert at(1, 8) == {}                       # before the open nothing is bought
    got = at(1, 10)
    assert set(got) == {"A", "R"} and got["A"]["entry"] == 101 and got["A"]["entry_date"] == "2026-08-04" and got["A"]["index_entry"] == 20010
    assert got["A"]["due_date"] is None and got["R"]["due_date"] == days[63].isoformat()  # 63 sessions after the close of session 0
    assert set(at(1, 19, seen=1)) == {"A", "R"}  # in the evening it is already tomorrow's ranking: no second entry
    assert "A" in at(4, 10)
    assert "A" in at(4, 19, a=66.0, seen=4)      # Friday's review: rank 66, sold on Monday
    left = at(5, 10, a=66.0)
    rec = d.store.signal_record("IN")
    a = rec["closed"][0]
    assert set(left) == {"R"} and (a["outcome"], a["exit"], a["exit_date"], a["index_exit"]) == ("rank", 105, "2026-08-10", 20050)
    assert a["ret"] == pytest.approx(105 / 101 - 1 - d.screener.cost) and rec["summary"]["closed"] == 1 and rec["old"]["closed"] == 0
    full["R.NS"] = full["R.NS"] / 2              # a 1:2 split re-adjusts the whole history
    assert set(at(63, 10, a=50.0)) == {"R"} and set(at(63, 17, a=50.0)) == set()
    r = d.store.signal_record("IN")["closed"][0]
    assert r["outcome"] == "time" and r["ret"] == pytest.approx(263.5 / 201 - 1 - d.screener.cost)  # on one price basis


def test_option_paper_trades_open_once_and_settle_at_expiry(tmp_path, monkeypatch):
    """The desk's top pick is paper-traded once per day and expiry, after 10:00,
    only if its EV survives slippage, and settles at the expiry-day close."""
    import pandas as pd

    from quantscreener.config import Settings
    from quantscreener.data.base import IST
    from quantscreener.engine import Engine

    days = pd.bdate_range("2026-11-02", periods=20).tz_localize(IST)
    closes = [22600.0] * 20
    closes[3], closes[8] = 22610.0, 23300.0  # expiry 1 settles inside the condor, expiry 2 above it

    class P:
        name = "stub"
        def history(self, sym, interval="1d", period="1y"):
            return pd.DataFrame({"open": closes, "high": closes, "low": closes, "close": closes,
                                 "volume": [1.0] * 20}, index=days)

    eng = Engine(settings=Settings(db_path=str(tmp_path / "o.db")), provider=P(), markets="IN")
    d = eng.desks["IN"]
    clock = {"now": days[0].to_pydatetime().replace(hour=9, minute=40), "open": True}
    monkeypatch.setattr(d.cal, "now", lambda: clock["now"])
    monkeypatch.setattr(d.cal, "is_open", lambda ts=None: clock["open"])

    def opt(expiry, ev, active=True):
        legs = [{"type": "P", "strike": 22300.0, "side": "SELL", "premium": 40.0},
                {"type": "P", "strike": 22100.0, "side": "BUY", "premium": 15.0},
                {"type": "C", "strike": 22900.0, "side": "SELL", "premium": 35.0},
                {"type": "C", "strike": 23100.0, "side": "BUY", "premium": 12.0}]
        return {"lot_size": 75, "summary": {"spot": 22600.0}, "expiry_forecast": {"date": expiry},
                "desk": {"sessions_to_expiry": 2 if active else 3, "max_sessions": 2, "active": active},
                "strategies": [{"name": "Iron condor (~1 SD)", "view": "range-bound", "legs": legs,
                                "expected_pnl_per_lot": ev, "prob_profit": 0.7, "max_loss_per_lot": -11250.0}]}

    e1, e2 = days[3].date().isoformat(), days[8].date().isoformat()
    d._log_option_trade(opt(e1, 400.0), 22600.0)
    assert d.store.open_option_trades("IN") == []  # before 10:00: no trade
    clock["now"] = clock["now"].replace(hour=11)
    d._log_option_trade(opt(e1, 400.0, active=False), 22600.0)  # expiry outside the desk's 1-2 sessions
    assert d.store.open_option_trades("IN") == []
    d._log_option_trade(opt(e1, 100.0), 22600.0)  # EV 100 < slippage 4 legs x 0.5 x 75 = 150: skipped
    assert d.store.open_option_trades("IN") == []
    d._log_option_trade(opt(e1, 400.0), 22600.0)
    d._log_option_trade(opt(e1, 400.0), 22600.0)  # same day and expiry: still one position
    clock["now"] = days[1].to_pydatetime().replace(hour=11)
    d._log_option_trade(opt(e2, 400.0), 22600.0)
    open_ = d.store.open_option_trades("IN")
    assert len(open_) == 2
    t = open_[0]
    assert [leg["fill"] for leg in t["legs"]] == [39.5, 15.5, 34.5, 12.5]  # slippage against us on every leg
    assert t["net_premium"] == (39.5 - 15.5 + 34.5 - 12.5) * 75 and t["expected_pnl"] == 400.0 - 150.0
    assert t["cost"] == 4 * 60.0

    # expiry day of the first trade, before close + 45 minutes: nothing settles yet
    clock.update(now=days[3].to_pydatetime().replace(hour=15, minute=50), open=False)
    d._score_option_trades()
    assert len(d.store.open_option_trades("IN")) == 2
    # long after both expiries
    clock["now"] = days[19].to_pydatetime().replace(hour=18)
    d._score_option_trades()
    rec = d.store.option_trade_record("IN")
    by = {r["expiry"]: r for r in rec["closed"]}
    assert by[e1]["settle"] == 22610.0 and by[e1]["outcome"] == "win"
    assert abs(by[e1]["pnl"] - (46.0 * 75 - 240.0)) < 1e-9  # every leg expires worthless: keep the credit
    # settle 23300: short 22900 call loses 400 - 34.5, long 23100 call gains 200 - 12.5, puts keep 39.5 - 15.5
    assert by[e2]["outcome"] == "loss" and abs(by[e2]["pnl"] - (-154.0 * 75 - 240.0)) < 1e-9
    sm = rec["summary"]
    assert sm["closed"] == 2 and sm["open"] == 0 and sm["win_rate"] == 0.5
    assert sm["by_strategy"]["Iron condor (~1 SD)"]["trades"] == 2


def test_snapshot_file_names_match_the_dashboard():
    """The published site's files are named the way web/app.js (staticPath) asks for them."""
    from quantscreener.snapshot import file_for
    assert file_for("/api/forecast?market=IN") == "api/forecast-IN.json"
    assert file_for("/api/stock/BAJAJ-AUTO?market=IN") == "api/stock_BAJAJ-AUTO-IN.json"
    assert file_for("/api/track-record?market=US") == "api/track-record-US.json"
    assert file_for("/api/alerts") == "api/alerts.json" and file_for("/api/markets") == "api/markets.json"
