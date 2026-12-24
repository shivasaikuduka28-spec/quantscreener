from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from quantscreener import alerts
from quantscreener.data.base import NSE
from quantscreener.picks import DailyPicks, select
from quantscreener.storage import Store

M = SimpleNamespace(id="IN", cal=NSE, currency_symbol="₹", name="India")


def _row(sym, score, signal="Buy candidate", price=100.0, tgt=110.0, stop=95.0, **kw):
    return {"symbol": sym, "name": sym, "signal": signal, "score": score, "price": price, "target_10d": tgt,
            "stop_loss": stop, "reward_risk": (tgt - price) / (price - stop), "entry_low": price - 2,
            "entry_high": price, "fair_value": 130, "upside_pct": 30, "p_up_10d": 0.6, "score_value": 80, **kw}


def test_select_keeps_only_tradeable_buy_candidates_best_first():
    rows = [_row("A", 70), _row("B", 80, signal="Strong buy candidate"), _row("C", 90, signal="Hold / watch"),
            _row("D", 85, tgt=102.0),                      # reward/risk 0.4
            _row("E", 88, earnings_in_sessions=3),         # results inside the window
            _row("F", 89, valuation_flag="unexplained_shock")]
    got = select(rows)
    assert [p["symbol"] for p in got] == ["B", "A"]
    assert "value 80" in got[0]["why"] and "+30% to fair value" in got[0]["why"]


def test_no_industry_fills_the_list_and_open_picks_are_not_repeated():
    bank = {"industry": "Banks - Regional", "sector": "Financial Services"}
    rows = [_row(f"BANK{i}", 90 - i, segment=("large", "mid")[i % 2], **bank) for i in range(6)]
    rows += [_row("NBFC", 80, segment="mid", industry="Credit Services", sector="Financial Services"),
             _row("INSURER", 79, segment="mid", industry="Insurance", sector="Financial Services"),
             _row("PHARMA", 70, segment="mid", industry="Drugs", sector="Healthcare"), _row("CEMENT", 69, segment="large", industry="Cement", sector="Basic Materials")]
    left = []
    got = [p["symbol"] for p in select(rows, held={"BANK0"}, left_out=left)]
    assert got == ["BANK2", "CEMENT", "BANK1", "NBFC", "PHARMA"]  # two banks, three financials, the rest of the market
    why = {x["symbol"]: x["why"] for x in left}
    assert why["BANK0"] == "already an open pick" and "Banks" in why["BANK3"] and "Financial" in why["INSURER"]


def test_a_stock_with_an_open_pick_waits_until_it_ends(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    day = lambda d, h=8: datetime(2026, 12, d, h, 40, tzinfo=NSE.tz)
    flat = lambda sym: _bars([(d.isoformat(), 100, 101, 99, 100) for d in NSE.next_trading_days(date(2026, 12, 7), 5)])
    screen = {"rows": [_row("A", 90), _row("B", 80)]}
    assert [p["symbol"] for p in dp.freeze(screen, None, day(8), True, flat)["picks"]] == ["A", "B"]
    assert dp.freeze(screen, None, day(9), True, flat)["picks"] == []
    stopped = lambda sym: _bars([("2026-12-08", 100, 101, 99, 100), ("2026-12-09", 99, 100, 90, 91), ("2026-12-10", 91, 92, 90, 91)]) if sym == "A" else flat(sym)
    assert [p["symbol"] for p in dp.freeze(screen, None, day(10), True, stopped)["picks"]] == ["A"]


def test_freeze_writes_once_before_the_open_and_pushes(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    pre = datetime(2026, 12, 11, 8, 40, tzinfo=NSE.tz)  # a Friday, 35 minutes before the open
    screen = {"rows": [_row("A", 70)], "generated_at": pre.isoformat()}
    assert dp.freeze(screen, None, pre, active=False) is None   # outside the window: nothing
    rec = dp.freeze(screen, None, pre, active=True)
    assert rec["before_open"] and [p["symbol"] for p in rec["picks"]] == ["A"]
    assert dp.freeze({"rows": [_row("Z", 99)]}, None, pre + timedelta(hours=1), active=True) is None  # never edited
    assert dp.get("2026-12-11")["picks"][0]["symbol"] == "A"
    (key, kind, title, body, *_), = alerts.picks_alerts(rec, M)
    assert kind == "picks" and "A: buy" in body and "2026-12-11" in title
    weekend = datetime(2026, 12, 12, 8, 40, tzinfo=NSE.tz)
    assert dp.freeze(screen, None, weekend, active=True) is None


def _bars(rows):
    idx = pd.DatetimeIndex([pd.Timestamp(d, tz=NSE.tz) for d, *_ in rows])
    return pd.DataFrame([r[1:] for r in rows], index=idx, columns=["open", "high", "low", "close"])


def test_mark_follows_the_pick_to_target_stop_or_time():
    p = {"price": 100.0, "target": 110.0, "stop": 95.0}
    made = date(2026, 12, 1)
    after = NSE.next_trading_days(made, 10, include_start=True)
    hit = DailyPicks.mark(p, made, True, _bars([("2026-11-28", 99, 100, 98, 99), ("2026-12-01", 101, 104, 100, 103),
                                               ("2026-12-02", 104, 111, 103, 110)]), after)
    assert hit["status"] == "target" and hit["entry"] == 101 and hit["exit"] == 110 and hit["exit_date"] == "2026-12-02"
    both = DailyPicks.mark(p, made, True, _bars([("2026-12-01", 100, 112, 94, 100)]), after)
    assert both["status"] == "stop"                  # a day touching both counts as the stop
    gap = DailyPicks.mark(p, made, True, _bars([("2026-12-01", 90, 92, 89, 91)]), after)
    assert gap["status"] == "not entered"            # opened below the stop: the plan was void
    later = DailyPicks.mark(p, made, True, _bars([("2026-12-01", 100, 101, 99, 100), ("2026-12-02", 90, 92, 89, 91)]), after)
    assert later["status"] == "stop" and later["exit"] == 90  # gapped through the stop later: filled at the open
    rows = [(d.isoformat(), 100, 101, 99, 100.5) for d in after]
    timed = DailyPicks.mark(p, made, True, _bars(rows), after)
    assert timed["status"] == "time" and timed["sessions"] == 10
    live = DailyPicks.mark(p, made, True, _bars(rows[:3]), after)
    assert live["status"] == "open" and live["return_pct"] == 0.5


def test_report_scores_earlier_lists(tmp_path):
    dp = DailyPicks(Store(str(tmp_path / "t.db")), M)
    for d, sym in [("2026-12-01", "A"), ("2026-12-02", "B")]:
        t = datetime.fromisoformat(d).replace(hour=8, minute=30, tzinfo=NSE.tz)
        dp.freeze({"rows": [_row(sym, 70)]}, None, t, active=True)
    bars = {"A": _bars([("2026-12-01", 100, 111, 99, 110)]), "B": _bars([("2026-12-02", 100, 101, 99, 101)])}
    rep = dp.report(lambda s: bars[s], datetime(2026, 12, 3, 12, tzinfo=NSE.tz))
    assert rep["latest"]["date"] == "2026-12-02" and not rep["is_today"]
    assert rep["latest"]["picks"][0]["status"] == "open"
    assert rep["history"][0]["picks"][0]["status"] == "target"
    s = rep["stats"]
    assert (s["closed"], s["hit_target"], s["open"], s["win_rate"]) == (1, 1, 1, 1.0)
