"""Every published signal is followed: where it stands, why it moved, what to do."""
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quantscreener import followup as fu
from quantscreener.markets import get_markets
from quantscreener.config import Settings
from quantscreener.equity.ranking import shown


@pytest.fixture(scope="module")
def m():
    return get_markets(Settings(synthetic=True, universe="nifty50"), "IN")["IN"]


def world(m):
    """Banks fall 6% while the market falls 2%; BANK0 falls 8%."""
    days = [d for d in pd.bdate_range("2026-11-02", "2026-12-15") if m.cal.is_trading_day(d.date())]
    ix = pd.DatetimeIndex(days).tz_localize("Asia/Kolkata")
    n, k = len(ix), 6  # the fall happens over the last k sessions

    def path(p0, total):
        c = np.full(n, float(p0))
        c[-k:] = p0 * (1 + total) ** (np.arange(1, k + 1) / k)
        return pd.DataFrame({"open": c, "high": c * 1.001, "low": c * 0.999, "close": c, "volume": 1e6}, index=ix)
    prices = {"BANK0": path(1000, -.08), **{f"BANK{i}": path(500 + i, -.06) for i in range(1, 7)}, **{f"IT{i}": path(300 + i, .01) for i in range(6)}}
    rows = [{"symbol": s, "industry": "Banks - Regional" if s.startswith("BANK") else "IT Services", "sector": "x", "signal": "Neutral", "score": 50.0,
             "price": float(p["close"].iloc[-1]), "name": s} for s, p in prices.items()]
    index = path(25000, -.02)["close"]
    return prices, rows, index, ix


def sig(ix, k=6, **kw):
    e = ix[-k - 1].date().isoformat()
    return {"id": 1, "symbol": "BANK0", "signal": "Buy candidate", "entry_date": e, "entry": 1000.0, "stop": 900.0, "target": 1100.0,
            "due_date": "2026-12-18", "index_entry": 25000.0, "outcome": None, **kw}


def test_the_move_is_split_into_parts_that_add_up(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)
    x = fu.build([sig(ix)], {"rows": rows}, prices, index, m.cal, now)["signals"][0]
    assert x["return_pct"] == pytest.approx(-8.0, abs=.01) and x["market_pct"] == pytest.approx(-2.0, abs=.01)
    assert x["group_pct"] == pytest.approx(-4.0, abs=.05) and x["own_pct"] == pytest.approx(-2.0, abs=.05)
    assert x["return_pct"] == pytest.approx(x["market_pct"] + x["group_pct"] + x["own_pct"], abs=.02)
    assert x["action"] == "watch" and "don't add" in x["text"] and "rank 50 of 100 (Neutral)" in x["text"]
    assert x["sessions_left"] == 3 and not x["ranked"]  # 16, 17, 18 December


def test_what_to_do(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)

    def one(s, **row):
        rs = [{**r, **row} if r["symbol"] == "BANK0" else r for r in rows]
        rep = fu.build([s], {"rows": rs}, prices, index, m.cal, now)
        return rep["signals"][0], fu.alerts(rep, m, now)
    assert "rank" not in one(sig(ix), signal="Not rated")[0]["text"]  # where no ranking passed the tests its order says nothing
    x, a = one(sig(ix, stop=930.0))
    assert x["action"] == "exit" and len(a) == 1 and a[0][1] == "exit" and a[0][4] == "high" and "stop hit" in a[0][2]
    assert "market was -2.0%" in a[0][3] and "industry -4.0% more" in a[0][3]
    x, a = one(sig(ix), signal="Buy list", score=95.0)
    assert x["action"] == "hold" and "rank 95" in x["text"] and not a
    x, a = one(sig(ix), signal="Avoid", score=12.0)
    assert x["action"] == "exit" and "Don't wait" in x["text"] and a[0][0].endswith(":gone")
    done = sig(ix, outcome="time", exit_date=ix[-1].date().isoformat(), exit=920.0, index_exit=24500.0)
    x, a = one(done)
    assert x["action"] == "closed" and "time limit" in x["text"] and len(a) == 1
    x, a = one({**done, "exit_date": ix[-3].date().isoformat()})
    assert not a and x["since_exit_pct"] is not None  # old news is not pushed again
    long_ago = {**done, "entry_date": "2026-09-01", "exit_date": "2026-09-15"}
    assert not fu.build([long_ago], {"rows": rows}, prices, index, m.cal, now)["signals"]


def test_the_last_day_is_said_while_there_is_time_to_sell(m):
    prices, rows, index, ix = world(m)
    last = ix[-1].date()
    at = lambda h, mi=0: datetime.combine(last, datetime.min.time(), m.cal.tz) + timedelta(hours=h, minutes=mi)

    def one(s, now, told=(), **row):
        rs = [{**r, **row} if r["symbol"] == "BANK0" else r for r in rows]  # rank 50, Neutral, unless said otherwise
        rep = fu.build([s], {"rows": rs}, prices, index, m.cal, now)
        return rep["signals"][0], [(a[0].split(":")[-1], a[2]) for a in fu.alerts(rep, m, now, told=lambda k: k.split(":")[-1] in told)]
    due = sig(ix, due_date=last.isoformat())
    said = ("time", "India BANK0: last day of its plan, sell by the close")
    x, a = one(due, at(8, 20))
    assert x["action"] == "exit" and "The plan says sell by then" in x["text"] and "rank 50 of 100 (Neutral)" in x["text"] and a == [said]
    assert one(sig(ix), at(8, 20))[1] == []                                   # three sessions left
    assert one(due, at(15, 40))[1] == []                                      # too late to say so
    # told once to go: a second reason to go is no news, a stop or a target is
    assert one(due, at(8, 20), told=("gone",))[1] == []
    assert one(due, at(11), told=("time",), signal="Avoid", score=10.0)[1] == []
    assert one({**due, "stop": 930.0}, at(11), told=("time",))[1] == [("stop", "India BANK0: stop hit, sell")]
    x, a = one({**due, "target": 915.0}, at(11), told=("time",))
    assert "At or above its target" in x["text"] and a == [("target", "India BANK0: target reached, sell")]
    # after the close: the same keys, so what was said in the session isn't repeated, and what no refresh saw is
    over = lambda how: one({**due, "outcome": how, "exit_date": last.isoformat(), "exit": 920.0, "index_exit": 24500.0}, at(16, 30))[1]
    assert over("time") == [("time", "India BANK0: time limit reached, close it")] and over("stop") == [("stop", "India BANK0: its stop was hit")]
    assert over("target") == [("target", "India BANK0: target reached")]


def test_a_stock_the_ranking_keeps_is_not_sold_because_an_old_plan_runs_out(m):
    """On 28 December 2026 Aurobindo Pharma was one of the day's picks, and the last day of an older signal said to sell it."""
    prices, rows, index, ix = world(m)
    last = ix[-1].date()
    now = datetime.combine(last, datetime.min.time(), m.cal.tz) + timedelta(hours=11)

    def one(signal, score, when=now, **kw):
        rs = [{**r, "signal": signal, "score": score} if r["symbol"] == "BANK0" else r for r in rows]
        rep = fu.build([sig(ix, due_date=last.isoformat(), **kw)], {"rows": rs}, prices, index, m.cal, when)
        return rep["signals"][0], fu.alerts(rep, m, when)
    x, a = one("Buy list", 99.0)
    assert x["action"] == "hold" and x["text"].startswith(f"Its plan ends with the close on {last.day} December, but the ranking would keep it: rank 99 of 100 (Buy list).") and not a
    assert "under 70" in x["text"]
    assert one("Hold", 75.0)[0]["action"] == "watch" and one("Hold", 75.0, target=915.0)[0]["text"].startswith("Its target of ₹915.00 has been reached")
    assert one("Hold", 75.0, target=915.0)[1] == [] and one("Neutral", 69.0)[0]["action"] == "exit"
    assert one("Hold", 75.0, stop=930.0)[1][0][0].endswith(":stop")          # a stop is a limit on the loss: that stands
    done = dict(exit_date=last.isoformat(), exit=920.0, index_exit=24500.0)
    x, a = one("Hold", 75.0, now + timedelta(hours=6), outcome="time", **done)
    assert x["action"] == "closed" and "If you still hold it, the ranking would keep it: rank 75 of 100 (Hold)" in x["text"] and not a
    assert one("Hold", 75.0, now + timedelta(hours=6), outcome="stop", **done)[1][0][2] == "India BANK0: its stop was hit"
    # where no ranking passed the tests, the plan is all there is
    assert one("Not rated", 99.0)[0]["action"] == "exit"


def test_a_sell_call_is_not_taken_back_over_a_point(m):
    """Bandhan Bank ranked 29 on 28 December 2026 ("reason gone, sell") and 30 the day after ("keep the stop")."""
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=11)

    def one(signal, score, said=("IN:exit:1:gone",), **kw):
        told = lambda key: key in said
        rs = [{**r, "signal": signal, "score": score} if r["symbol"] == "BANK0" else r for r in rows]
        rep = fu.build([sig(ix, market="IN", **kw)], {"rows": rs}, prices, index, m.cal, now, told=told)
        return rep["signals"][0], [a[0] for a in fu.alerts(rep, m, now, told)]
    x, a = one("Neutral", 30.4)
    assert (x["action"], x["why"]) == ("exit", "gone") and "now at rank 30 of 100 (Neutral), still under the 70" in x["text"]
    assert a == ["IN:exit:1:gone"]                                            # the same key: it isn't sent again
    assert one("Neutral", 30.4, said=())[0]["action"] == "watch"              # nobody was told to sell
    assert one("Hold", 74.0)[0]["action"] == "watch" and "Keep the stop" in one("Hold", 74.0)[0]["text"]  # the ranking would keep it now
    assert one("Neutral", 30.4, stop=930.0)[0]["why"] == "stop"
    done = dict(outcome="time", exit_date=ix[-1].date().isoformat(), exit=920.0, index_exit=24500.0)
    assert one("Neutral", 30.4, **done)[0]["action"] == "closed"


def test_a_rank_is_shown_on_the_right_side_of_the_line(m):
    """On 29 December 2026 LIC, a little under 70, was shown as "rank 70 of 100 (Neutral)", with 70 the rank a stock must keep."""
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=11)
    rs = [{**r, "signal": "Neutral", "score": 69.6} if r["symbol"] == "BANK0" else r for r in rows]
    assert "rank 69 of 100 (Neutral)" in fu.build([sig(ix)], {"rows": rs}, prices, index, m.cal, now)["signals"][0]["text"]
    assert [shown(x) for x in (100.0, 99.9, 70.0, 69.9, 29.7)] == [100, 99, 70, 69, 29]


def test_the_ranking_s_signals_follow_the_weekly_rule(m):
    """Kept while in the top 30% at the weekly review: no stop, no target, no time limit."""
    prices, rows, index, ix = world(m)  # the last session is Tuesday 15 December
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)
    s = sig(ix, signal="Buy list", stop=None, target=None, due_date=None)

    def one(reviews=None, s=s, **row):
        rs = [{**r, **row} if r["symbol"] == "BANK0" else r for r in rows]
        rep = fu.build([s], {"rows": rs}, prices, index, m.cal, now, reviews=reviews)
        return rep["signals"][0], fu.alerts(rep, m, now)
    x, a = one(signal="Hold", score=84.0)
    assert x["action"] == "hold" and x["ranked"] and x["sessions_left"] is None and "18 December" in x["text"] and not a
    x, a = one(signal="Neutral", score=61.0, cautions=[{"kind": "news", "text": "Bad news for its sector on 14 December: y"}])
    assert x["action"] == "watch" and "under 70" in x["text"] and "Look twice: bad news" in x["text"] and not a
    rev = {"2026-12-11": {"as_of": "2026-12-11", "for": "2026-12-14", "ranks": {"BANK0": 61.0}}}
    x, a = one(rev, signal="Neutral", score=61.0)
    assert x["action"] == "exit" and "sell at the open on 14 December" in x["text"] and a[0][0].endswith(":rank") and "top 30%" in a[0][2]
    told = a[0][0]
    assert one({"2026-12-04": {**rev["2026-12-11"], "for": "2026-12-07"}}, signal="Hold", score=84.0)[0]["action"] == "hold"  # decided before it was bought
    # a 1:2 split since: the entry is read from today's price history
    half = {k: (v / 2 if k == "BANK0" else v) for k, v in prices.items()}
    y = fu.build([s], {"rows": [{**r, "price": 460.0} if r["symbol"] == "BANK0" else r for r in rows]}, half, index, m.cal, now)["signals"][0]
    assert y["entry"] == 500.0 and y["return_pct"] == pytest.approx(-8.0, abs=.01)
    x, a = one(s=sig(ix, signal="Good results", stop=None, target=None, due_date="2027-03-05"), signal="Neutral", score=40.0)
    assert x["action"] == "hold" and "5 March" in x["text"]
    x, a = one(s={**s, "outcome": "rank", "exit_date": "2026-12-14", "exit": 950.0, "index_exit": 24800.0})
    assert x["action"] == "closed" and "top 30%" in x["text"] and not a
    # reviewed only on the morning it is sold: the first refresh after the open still says so, under the same key
    x, a = one(s={**s, "outcome": "rank", "exit_date": now.date().isoformat(), "exit": 950.0, "index_exit": 24800.0})
    assert a[0][0] == told and "sold at today's open" in a[0][2] and "950.00" in a[0][3]


def test_missing_data_does_not_break_the_page(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)
    x = fu.build([sig(ix, symbol="GONE", stop=None, target=None)], None, {}, index, m.cal, now)["signals"][0]
    assert x["price"] is None and x["return_pct"] is None and x["action"] == "hold"


def test_closes_payload_is_compact_and_aligned(m):
    prices, rows, index, ix = world(m)
    c = fu.closes_payload(prices, index, rows, n=10)
    assert len(c["dates"]) == len(c["index"]) == len(c["closes"]["BANK0"]) == 10
    assert c["groups"]["BANK0"] == "Banks - Regional" and c["closes"]["BANK0"][-1] == 920.0


def test_banks_are_compared_with_their_own_kind():
    """State-run and private banks part ways too often for one average to say why either moved."""
    state, private = ["SBIN", "PNB", "CANBK", "UNIONBANK", "INDIANB"], ["AXISBANK", "HDFCBANK", "ICICIBANK", "KOTAKBANK", "AUBANK", "IDBI"]
    g = fu.groups_of([{"symbol": s, "industry": "Banks - Regional", "sector": "Financial Services"} for s in state + private])
    assert {g[s] for s in state} == {"State-run banks"} and {g[s] for s in private} == {"Private banks"}
    g = fu.groups_of([{"symbol": s, "industry": "Banks - Regional", "sector": "Financial Services"} for s in state[:2] + private])
    assert g["SBIN"] == "Financial Services" and g["AXISBANK"] == "Private banks"  # too few of a kind: the wider group


def test_big_days_are_the_largest_moves_of_the_last_month(m):
    prices, rows, index, ix = world(m)
    c = fu.closes_frame(prices)
    c.iloc[-3, c.columns.get_loc("IT0")] *= 1.05           # up 5% and back the next session
    big = fu.big_days(c, n=2)
    days = [d.isoformat() for d in c.index]
    assert big["IT0"] == [(days[-4], days[-3], 1), (days[-3], days[-2], -1)]
    assert len(big["BANK0"]) == 2 and all(w == -1 for *_, w in big["BANK0"]) and "IT1" not in big  # never moved 1% in a day
    assert fu.big_days(c.iloc[:1]) == {} and fu.big_days(pd.DataFrame()) == {}


def test_a_signal_shows_the_news_of_its_worst_day_first():
    e = lambda t: {"when": "x", "title": t}
    big = [("2026-12-15", "2026-12-16", -1), ("2026-12-17", "2026-12-18", 1), ("2026-12-18", "2026-12-21", -1), ("2026-12-10", "2026-12-11", -1)]
    on = {"2026-12-16": [e("ruling"), e("second report")], "2026-12-18": [e("relief")], "2026-12-11": [e("before the signal")]}
    new = [e("newest"), e("ruling"), e("older")]
    titles = lambda **kw: [x["title"] for x in fu.reasons_first({"entry_date": "2026-12-11", "return_pct": -3.0, "ranked": False, **kw}, big, on, new)]
    assert titles() == ["ruling", "newest", "older"]                                # its worst day, then the newest, each once
    assert titles(return_pct=2.0) == ["relief", "newest", "ruling"]                 # up since: what lifted it
    assert titles(ranked=True) == ["ruling", "before the signal", "newest"]         # bought at that day's open, so the day counts
    assert titles(exit_date="2026-12-15") == ["newest", "ruling", "older"]          # sold before the big days
