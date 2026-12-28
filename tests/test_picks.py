"""Daily picks: chosen once before the open, followed by the tested rule."""
from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from quantscreener import alerts
from quantscreener.book import log_review
from quantscreener.data.base import NSE
from quantscreener.picks import DailyPicks, select, weakest
from quantscreener.storage import Store

M = SimpleNamespace(id="IN", cal=NSE, currency="INR", currency_symbol="₹", name="India", index_symbol="^NSEI", segments={"A": "large"})


def _row(sym, score, signal="Buy list", price=100.0, **kw):
    return {"symbol": sym, "name": sym, "signal": signal, "score": score, "price": price, "win_63": 59.6, "avg_63": 6.1, "win_21": 55.2, "avg_21": 1.8, **kw}


def _bars(rows):
    ix = pd.DatetimeIndex([pd.Timestamp(d, tz=NSE.tz) for d, *_ in rows])
    return pd.DataFrame([r[1:] for r in rows], index=ix, columns=["open", "high", "low", "close"], dtype=float)


def _flat(start, n, px=100.0):
    return _bars([(d.isoformat(), px, px + 1, px - 1, px) for d in NSE.next_trading_days(start, n, include_start=True)])


def test_only_the_buy_list_is_picked_best_first():
    rows = [_row("A", 95), _row("B", 97), _row("C", 85, signal="Hold"), _row("D", 99, signal="Wait", gate_note="fell 14% on 10 December"),
            _row("E", 98, cautions=[{"kind": "surveillance", "text": "On NSE's surveillance list: ASM stage 1"}]), _row("F", 60, signal="Neutral", good_results=True, results={"move": 2.1})]
    left = []
    got = select(rows, left)
    assert [(p["symbol"], p["kind"]) for p in got] == [("F", "Good results"), ("B", "Buy list"), ("A", "Buy list")]  # fresh results first: they can't wait
    assert got[0]["win_63"] == 62.51 and got[1]["win_63"] == 59.6 and "2.1 times" in got[0]["why"]  # each kind with its own odds
    why = {x["symbol"]: x["why"] for x in left}
    assert "fell 14%" in why["D"] and "surveillance" in why["E"] and "C" not in why


def test_no_industry_fills_the_list():
    bank = {"industry": "Banks - Regional", "sector": "Financial Services"}
    rows = [_row(f"BANK{i}", 99 - i, segment=("large", "mid")[i % 2], **bank) for i in range(6)]
    rows += [_row("NBFC", 93, segment="mid", industry="Credit Services", sector="Financial Services"),
             _row("INSURER", 92.5, segment="mid", industry="Insurance", sector="Financial Services"),
             _row("PHARMA", 92, segment="mid", industry="Drugs", sector="Healthcare"), _row("CEMENT", 91, segment="large", industry="Cement", sector="Basic Materials")]
    left = []
    got = [p["symbol"] for p in select(rows, left)]
    assert got == ["BANK0", "CEMENT", "BANK1", "NBFC", "PHARMA"]  # two banks, three financials, the rest of the market
    why = {x["symbol"]: x["why"] for x in left}
    assert "Banks" in why["BANK2"] and "Financial" in why["INSURER"]


def test_the_weakest_are_named_too():
    rows = [_row("A", 95, segment="large"), _row("X", 3, "Avoid", segment="large"), _row("Y", 1, "Avoid", segment="large"), _row("Z", 2, "Avoid", segment="small")]
    assert [x["symbol"] for x in weakest(rows)] == ["Y", "X", "Z"]


def test_freeze_writes_once_before_the_open_and_pushes(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    pre = datetime(2026, 12, 11, 8, 40, tzinfo=NSE.tz)  # a Friday, 35 minutes before the open
    screen = {"rows": [_row("A", 95)], "generated_at": pre.isoformat(), "rated": True, "ranking": {"as_of": "2026-12-10"}}
    assert dp.freeze(screen, None, pre, active=False) is None   # outside the window: nothing
    rec = dp.freeze(screen, None, pre, active=True)
    assert rec["before_open"] and rec["ranking_as_of"] == "2026-12-10" and [p["symbol"] for p in rec["picks"]] == ["A"]
    screen["rows"].append(_row("B", 99))
    assert dp.freeze(screen, None, pre, active=True) is None and len(dp.get("2026-12-11")["picks"]) == 1  # never edited
    (key, kind, title, body, *_), = alerts.picks_alerts(rec, M)
    assert key == "IN:picks:2026-12-11" and "1 new" in title and "A: rank 95" in body and "60 of 100" in body
    assert dp.freeze(screen, None, datetime(2026, 12, 12, 8, 40, tzinfo=NSE.tz), active=True) is None  # Saturday
    assert alerts.picks_alerts({**rec, "rated": False}, M) == []  # nothing to push where nothing passed the tests


def test_no_picks_from_an_old_ranking(tmp_path):
    """If neither NSE's files nor our own prices can be read, the list stops instead of repeating last week's."""
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    pre = datetime(2026, 12, 28, 8, 40, tzinfo=NSE.tz)  # Monday after a long weekend: the last session was the 24th
    screen = {"rows": [_row("A", 95)], "rated": True, "ranking": {"as_of": "2026-12-21"}}  # three sessions behind
    assert dp.freeze(screen, None, pre, True) is None and dp.days() == []
    screen["ranking"]["as_of"] = "2026-12-22"  # two: late, but good enough
    assert dp.freeze(screen, None, pre, True)["ranking_as_of"] == "2026-12-22"


def test_a_pick_is_kept_until_a_weekly_review_drops_it(tmp_path):
    """Bought at the open of its day, shown as "still on the list" while it lasts, sold at the open after the review."""
    st = Store(str(tmp_path / "t.db"))
    dp = DailyPicks(st, M)
    at = lambda d, h=8, mo=12: datetime(2026, mo, d, h, 40, tzinfo=NSE.tz)
    path = {7: (100, 100), 8: (102, 104), 9: (105, 106), 10: (106, 108), 11: (108, 110), 14: (111, 109), 15: (108, 107)}
    px = _bars([(f"2026-12-{d:02d}", o, max(o, c) + 1, min(o, c) - 1, c) for d, (o, c) in path.items()])
    hist = lambda until: lambda sym: px[px.index <= pd.Timestamp(f"2026-12-{until:02d}", tz=NSE.tz)]
    screen = {"rows": [_row("A", 95)], "rated": True}
    dp.freeze(screen, None, at(8), True, hist(7), {})
    again = dp.freeze(screen, None, at(9), True, hist(8), {})
    assert again["picks"][0]["since"] == "2026-12-08"
    (_, _, title, body, *_), = alerts.picks_alerts(again, M)
    assert "nothing new" in title and "Still on the list: A" in body
    rep = dp.report(hist(10), at(10, 18), {})
    (p,) = rep["positions"]  # two lists, one position
    assert p["status"] == "open" and p["entry"] == 102 and p["return_pct"] == pytest.approx(100 * (108 / 102 - 1) - .25, abs=.01)
    assert p["index_pct"] == pytest.approx(8.0)  # from the close before the entry
    # Friday's close: rank 64, so it goes at Monday's open
    rev = log_review(st, M, {"as_of": "2026-12-11", "rows": {"A": {"rank": 64.0}}}, at(11, 19))
    assert rev["2026-12-11"]["for"] == "2026-12-14"
    rep = dp.report(hist(15), at(15, 18), rev)
    (p,) = rep["positions"]
    assert p["status"] == "sold" and p["exit"] == 111 and p["exit_date"] == "2026-12-14" and p["rank_out"] == 64
    assert rep["stats"]["closed"] == 1 and rep["stats"]["closed_won_pct"] == 100
    # back on the list later: a new position
    dp.freeze(screen, None, at(16), True, hist(15), rev)
    assert dp.get("2026-12-16")["picks"][0]["since"] is None


def test_reviews_are_kept_and_survive_missed_days(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    at = lambda d, h=19: datetime(2026, 12, d, h, 0, tzinfo=NSE.tz)
    rk = lambda d, r: {"as_of": f"2026-12-{d:02d}", "rows": {"A": {"rank": r}}}
    assert list(log_review(st, M, rk(9, 90.0), at(9))) == ["2026-12-04"]                 # midweek: the week before counts as the first review
    assert list(log_review(st, M, rk(10, 50.0), at(10))) == ["2026-12-04"]               # nothing new until the week ends
    assert log_review(st, M, rk(14, 55.0), at(14))["2026-12-11"]["for"] == "2026-12-15"  # Friday's was missed: held on Monday for Tuesday
    assert log_review(st, M, None, at(15))["2026-12-11"]["ranks"] == {"A": 55.0}


def test_odds_are_checked_after_21_and_63_sessions(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    dp.freeze({"rows": [_row("A", 95)], "rated": True}, None, datetime(2026, 8, 3, 8, 40, tzinfo=NSE.tz), True)
    px = _flat(date(2026, 7, 27), 80)
    held = px.index[[ts.date() >= date(2026, 8, 3) for ts in px.index]]
    px.loc[held[20], "close"] = 110.0   # the 21st session's close
    px.loc[held[62], "close"] = 90.0    # the 63rd
    now = held[70].to_pydatetime().replace(hour=18)
    p = dp.report(lambda s: px, now)["positions"][0]
    assert p["day_21_pct"] == pytest.approx(9.75) and p["day_63_pct"] == pytest.approx(-10.25)
    assert dp.report(lambda s: px, now)["stats"]["day_21"] == {"n": 1, "won_pct": 100.0, "avg_pct": 9.75}


def test_results_trades_end_after_63_sessions(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    dp.freeze({"rows": [_row("A", 60, "Neutral", good_results=True, results={"move": 1.8})], "rated": True}, None, datetime(2026, 8, 3, 8, 40, tzinfo=NSE.tz), True)
    px = _flat(date(2026, 7, 27), 90)
    held = [ts for ts in px.index if ts.date() >= date(2026, 8, 3)]
    reviews = {"2026-08-07": {"as_of": "2026-08-07", "for": "2026-08-10", "ranks": {"A": 10.0}}}  # the weekly rule doesn't touch it
    p = dp.report(lambda s: px, held[61].to_pydatetime().replace(hour=18), reviews)["positions"][0]
    assert p["status"] == "open"
    p = dp.report(lambda s: px, held[62].to_pydatetime().replace(hour=18), reviews)["positions"][0]
    assert p["status"] == "time" and p["exit_date"] == held[62].date().isoformat() and p["sessions"] == 63


def test_lists_from_before_the_ranking_keep_their_own_plan(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    dp = DailyPicks(st, M)
    old = lambda sym: {"symbol": sym, "name": sym, "signal": "Buy candidate", "score": 70, "price": 100.0, "target": 110.0, "stop": 95.0, "segment": "large"}
    st.put("picks:IN:2026-12-08", {"date": "2026-12-08", "market": "IN", "before_open": True, "picks": [old("HIT"), old("STOP"), old("OPEN"), old("GAP")]})
    st.put("picks:IN:days", ["2026-12-08"])
    px = {"HIT": _bars([("2026-12-08", 100, 103, 99, 102), ("2026-12-09", 103, 112, 102, 111)]),
          "STOP": _bars([("2026-12-08", 100, 112, 94, 100)]),  # touched both: the stop is assumed
          "OPEN": _bars([("2026-12-08", 100, 103, 99, 102), ("2026-12-09", 102, 104, 101, 104)]),
          "GAP": _bars([("2026-12-08", 94, 96, 93, 95)]), "^NSEI": _flat(date(2026, 12, 1), 8)}
    rep = dp.report(px.__getitem__, datetime(2026, 12, 9, 18, 0, tzinfo=NSE.tz))
    by = {p["symbol"]: p for p in rep["latest"]["picks"]}
    assert (by["HIT"]["status"], by["HIT"]["return_pct"]) == ("target", 10.0) and (by["STOP"]["status"], by["STOP"]["return_pct"]) == ("stop", -5.0)
    assert by["OPEN"]["status"] == "open" and by["GAP"]["status"] == "not entered"
    assert rep["positions"] == [] and rep["stats"]["picks"] == 0  # the new record starts clean
    assert rep["old_stats"]["closed"] == 2 and rep["old_stats"]["avg_pct"] == 2.5 and rep["old_stats"]["not_entered"] == 1


def test_an_old_pick_is_open_until_its_last_close(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    dp = DailyPicks(st, M)
    st.put("picks:IN:2026-12-08", {"date": "2026-12-08", "market": "IN", "before_open": True, "picks": [
        {"symbol": "A", "name": "A", "signal": "Buy candidate", "score": 70, "price": 100.0, "target": 110.0, "stop": 95.0, "segment": "large"}]})
    st.put("picks:IN:days", ["2026-12-08"])
    px = _flat(date(2026, 12, 1), 30)
    px = px[[ts.date() <= date(2026, 12, 21) for ts in px.index]]  # the tenth session
    seen = lambda h, m=0: dp.report(lambda s: px, datetime(2026, 12, 21, h, m, tzinfo=NSE.tz))["latest"]["picks"][0]["status"]
    assert (seen(9, 7), seen(12), seen(16)) == ("open", "open", "time")


def test_one_bad_symbol_does_not_hide_the_rest(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    dp.freeze({"rows": [_row("A", 95), _row("BAD", 96)], "rated": True}, None, datetime(2026, 12, 8, 8, 40, tzinfo=NSE.tz), True)

    def hist(sym):
        if sym == "BAD":
            raise ValueError("no such symbol")
        return _flat(date(2026, 12, 1), 8)
    got = {p["symbol"]: p["status"] for p in dp.report(hist, datetime(2026, 12, 9, 18, 0, tzinfo=NSE.tz))["positions"]}
    assert got == {"A": "open", "BAD": "error"}


def test_the_furthest_a_price_went_in_the_last_sessions():
    """What a headline's figure is held against: from the close before, up or down, the day's extremes included."""
    from quantscreener.equity.screener import Screener
    ix = pd.date_range("2026-12-14", periods=9, freq="B")
    df = pd.DataFrame({"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0}, index=ix)
    df.loc[ix[1], "low"] = 60.0                         # too long ago
    df.loc[ix[-2], ["low", "close"]] = [88.0, 95.0]     # 12% down on the day, half of it won back
    s = Screener.__new__(Screener)
    s._prices = {"A": df, "NEW": df.tail(1)}
    assert s.moves() == {"A": pytest.approx(0.12)}
