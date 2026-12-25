"""The morning brief and the options alert: when they fire, and what they say."""
from datetime import datetime

from quantscreener import alerts
from quantscreener.config import Settings
from quantscreener.data.base import ET, IST
from quantscreener.markets import get_markets

S = Settings(_env_file=None)
MK = get_markets(S, "IN,US")
IN, US = MK["IN"], MK["US"]

LEGS = [{"type": "P", "strike": 26000.0, "side": "SELL", "premium": 40.0},
        {"type": "P", "strike": 25800.0, "side": "BUY", "premium": 15.0}]
BEST = {"name": "Bull put spread", "view": "mildly bullish", "legs": LEGS, "expected_pnl_per_lot": 400.0,
        "prob_profit": 0.7, "max_loss_per_lot": -13125.0, "ev_to_risk": 0.2}
BACKTEST = {"trades": 103, "return_on_risk": 0.084, "t_stat": 0.9, "avg_expected": 1090.0, "avg_realised": 650.0,
            "start": "2024-07-08", "end": "2026-12-03"}
FED = {"name": "Fed rate decision", "region": "US", "kind": "rates", "at": "2026-12-10T00:30:00+05:30",
       "when": "Thu 10 Dec 00:30"}


def options(active=True, sessions=2, **desk):
    return {"summary": {"expiry": "2026-12-08"}, "vol_view": "Implied volatility is rich vs the model",
            "strategies": [BEST], "desk": {"sessions_to_expiry": sessions, "max_sessions": 2, "active": active, **desk}}


def state(opt=None, day="2026-12-04"):
    row = {"name": "Next session close", "date": day, "median": 26250.0,
           "low90": 25900.0, "high90": 26600.0, "low50": 26100.0, "high50": 26400.0, "p_up": 0.55,
           "median_change_pct": 0.21}
    cues = [{"name": "Nifty 50", "price": 26200.0, "change_pct": 0.1},
            {"name": "Bank Nifty", "price": 59000.0, "change_pct": 2.5},  # domestic: yesterday's move, not a cue
            {"name": "India VIX", "price": 13.4, "change_pct": 3.0},
            {"name": "S&P 500", "price": 6800.0, "change_pct": -1.2},
            {"name": "Nasdaq", "price": 23000.0, "change_pct": -1.6},
            {"name": "Brent", "price": 70.0, "change_pct": 0.4}]
    return {"forecast": {"headline": {"rows": [row]}}, "cues": cues, "options": opt,
            "flows": {"fii_net": -1234.6, "dii_net": 2345.6, "date": "03-Dec-2026"}}


SCREEN = {"rows": [{"symbol": "TCS", "score": 98.0, "signal": "Buy list"},
                   {"symbol": "ITC", "score": 95.0, "signal": "Wait"},
                   {"symbol": "INFY", "score": 92.4, "signal": "Buy list"}]}
NEWS = {"sentiment": {"score": -0.18, "n": 42}}


def brief(at, st=None, m=IN, s=S, force=False):
    return alerts.brief_alerts(st or state(options()), SCREEN, NEWS, s, m, at, force=force)


def test_brief_fires_once_a_day_in_the_hour_before_the_open():
    out = brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST))
    assert len(out) == 1
    key, kind, title, body, prio, payload = out[0]
    assert (key, kind, prio) == ("IN:brief:2026-12-04", "brief", "default")
    assert title == "Nifty 50 today: 26,100-26,400 likely (50% range)"
    assert payload == {"market": "IN", "date": "2026-12-04", "session": "2026-12-04"}
    lines = body.split("\n")
    assert lines[0] == "Close: median 26,250 (+0.21%), 90% range 25,900-26,600. P(up) 55% from the last close, opening gap included."
    # overseas markets only, biggest moves first; Indian indices haven't traded since yesterday
    assert lines[1] == "Overnight: Nasdaq −1.6%, S&P 500 −1.2%, Brent +0.4%. India VIX 13.4."
    assert lines[2] == "FII −1,235 cr, DII +2,346 cr (03-Dec-2026)."
    assert lines[3] == "Events for today's session: RBI policy decision 10:00."
    assert lines[4] == "Options, expiry 2026-12-08 (2 sessions away): on paper Bull put spread comes first, EV ₹400/lot, POP 70%."
    # as it really is before the open: the prices are yesterday's, so nothing is said to be a buy at them
    early = brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST), st=state(options(shut=True)))[0][3]
    assert "at the last closing prices Bull put spread comes first" in early and "on paper" not in early
    assert "P(up) 55%.\n" in brief(datetime(2026, 12, 4, 9, 30, tzinfo=IST))[0][3]  # open: counted from the price now
    assert lines[5] == "Top of the ranking: TCS 98, INFY 92."
    assert lines[6] == "News tone negative (−0.18, 42 headlines)."
    # the window: from an hour before the open to 30 minutes after it, on trading days only
    assert brief(datetime(2026, 12, 4, 9, 45, tzinfo=IST))
    assert brief(datetime(2026, 12, 4, 8, 14, tzinfo=IST)) == []
    assert brief(datetime(2026, 12, 4, 9, 46, tzinfo=IST)) == []
    assert brief(datetime(2026, 12, 5, 8, 40, tzinfo=IST)) == []  # Saturday
    assert brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST), s=Settings(_env_file=None, alert_morning_brief=False)) == []
    assert brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST), st={"forecast": {}}) == []  # no forecast yet


def test_brief_marks_events_that_are_already_out():
    # 10 December 2026, 09:00 New York: the CPI came out at 08:30; the Fed decided the day before
    out = brief(datetime(2026, 12, 10, 9, 0, tzinfo=ET), st=state(None, "2026-12-10"), m=US)
    key, _, title, body, _, _ = out[0]
    assert key == "US:brief:2026-12-10" and title.startswith("S&P 500 today:")
    assert "Events for today's session: US CPI inflation (November) 08:30 (already out)." in body
    assert "Fed" not in body and "Options" not in body and "FII" not in body.replace("FII/DII", "")


def test_brief_after_the_close_is_about_the_next_session():
    # forced (the `once` command) on Friday evening: Monday's close, with Friday's US jobs report
    assert brief(datetime(2026, 12, 4, 20, 0, tzinfo=IST), st=state(options(), "2026-12-07")) == []
    _, _, title, body, _, payload = brief(datetime(2026, 12, 4, 20, 0, tzinfo=IST), st=state(options(), "2026-12-07"),
                                          force=True)[0]
    assert title == "Nifty 50 on Mon 07 Dec: 26,100-26,400 likely (50% range)" and payload["session"] == "2026-12-07"
    assert "Events for the Mon 07 Dec session: US jobs report (November) 19:00 (already out)." in body
    body = brief(datetime(2026, 12, 5, 11, 0, tzinfo=IST), st=state(options(), "2026-12-07"), force=True)[0][3]
    assert "US jobs report (November) Fri 19:00 (already out)" in body  # seen on Saturday: the day is named


def test_brief_says_when_the_options_desk_waits():
    body = brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST), st=state(options(active=False, sessions=3)))[0][3]
    assert "Options: the desk waits (expiry 2026-12-08 is 3 sessions away; it trades expiries 1-2 sessions away)." in body
    body = brief(datetime(2026, 12, 4, 8, 40, tzinfo=IST), st=state(options(active=False, sessions=0)))[0][3]
    assert "expiry 2026-12-08 is today;" in body


def test_options_alert_only_for_the_desks_expiries_with_its_record():
    assert alerts.options_alerts(options(active=False, sessions=3), S, IN) == []
    # no idea goes to the phone without a record that shows an edge, unless every idea is asked for
    assert alerts.options_alerts(options(backtest=BACKTEST), S, IN) == [] == alerts.options_alerts(options(), S, IN)
    assert alerts.options_alerts(options(backtest={**BACKTEST, "t_stat": -2.4}), S, IN) == []
    every = Settings(_env_file=None, alert_options_min_t=0)
    out = alerts.options_alerts(options(backtest=BACKTEST, events=[FED]), every, IN)
    key, kind, title, body, _, payload = out[0]
    assert key == "IN:opt:2026-12-08:Bull put spread" and kind == "options"
    assert payload["strategy"]["name"] == "Bull put spread"
    assert ("Backtest (103 trades on real NSE prices): made ₹650 a trade vs ₹1,090 expected, "
            "t +0.9 (below 2: could be luck).") in body
    assert "Before expiry: Fed rate decision Thu 10 Dec 00:30." in body
    assert "the forecast's range does not" in body
    # a significant record drops the caveat; no record, no sentence
    strong = alerts.options_alerts(options(backtest={**BACKTEST, "t_stat": 2.4}), S, IN)[0][3]
    assert "t +2.4." in strong and "could be luck" not in strong
    assert "Backtest" not in alerts.options_alerts(options(), every, IN)[0][3]
    # weak ideas never alert
    weak = options()
    weak["strategies"] = [{**BEST, "prob_profit": 0.5}]
    assert alerts.options_alerts(weak, every, IN) == []
