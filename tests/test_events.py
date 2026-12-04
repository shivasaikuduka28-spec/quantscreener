"""The scheduled-events calendar: which session's close each event moves first,
per market, and the staleness checks for the hand-kept dates."""
from datetime import date, datetime, timedelta

from quantscreener.data import base, events
from quantscreener.data.base import ET, IST, NSE, NYSE


def names(cal, d, market):
    return [e.name for e in events.session_events(cal, d, market)]


def test_events_are_sorted_timezone_aware_and_on_weekdays():
    assert list(events.EVENTS) == sorted(events.EVENTS, key=lambda e: e.when)
    assert len(set(events.EVENTS)) == len(events.EVENTS)
    for e in events.EVENTS:
        assert e.when.tzinfo is not None and e.when.weekday() < 5
        assert e.region in ("IN", "US") and e.kind in ("rates", "inflation", "jobs", "budget")
    # roughly one CPI and one jobs report a month, eight Fed decisions a year
    assert sum(e.kind == "inflation" for e in events.EVENTS) >= 12
    assert sum(e.kind == "jobs" for e in events.EVENTS) >= 12
    assert sum(e.name == events.FED and e.when.year == 2027 for e in events.EVENTS) == 7  # plus Dec 2026 and Jan 2028


def test_us_data_moves_that_day_in_new_york_and_the_next_nifty_session():
    # Friday 4 December 2026, 08:30 New York = 19:00 IST, after NSE's 15:30 close
    assert "US jobs report (November)" in names(NYSE, date(2026, 12, 4), "US")
    assert "US jobs report (November)" not in names(NSE, date(2026, 12, 4), "IN")
    assert "US jobs report (November)" in names(NSE, date(2026, 12, 7), "IN")  # the Monday


def test_fed_decision_lands_overnight_for_india():
    # Wednesday 9 December 2026, 14:00 New York = Thursday 00:30 IST
    assert events.FED in names(NYSE, date(2026, 12, 9), "US")
    assert events.FED not in names(NSE, date(2026, 12, 9), "IN")
    assert events.FED in names(NSE, date(2026, 12, 10), "IN")


def test_indian_events_move_only_india():
    assert events.RBI in names(NSE, date(2026, 12, 4), "IN")  # 10:00 IST, inside that day's session
    assert events.RBI not in names(NYSE, date(2026, 12, 4), "US")
    wide = events.events_between(datetime(2026, 11, 1, tzinfo=ET), datetime(2028, 3, 1, tzinfo=ET), "US")
    assert wide and all(e.region == "US" for e in wide)
    budget = next(e for e in events.EVENTS if e.kind == "budget")
    assert budget.when == datetime(2027, 2, 1, 11, 0, tzinfo=IST)
    assert "Union Budget" in names(NSE, date(2027, 2, 1), "IN")


def test_window_is_after_start_and_up_to_end():
    e = next(x for x in events.EVENTS if x.name == events.FED)
    hour = timedelta(hours=1)
    assert e in events.events_between(e.when - hour, e.when, "US")
    assert e not in events.events_between(e.when, e.when + hour, "US")


def test_upcoming_lists_future_events_with_the_session_they_move():
    now = datetime(2026, 12, 4, 18, 49, tzinfo=IST)  # after the RBI decision, before the US jobs report
    up = events.upcoming(NSE, "IN", now)
    assert [(u["name"], u["session"]) for u in up[:3]] == [
        ("US jobs report (November)", "2026-12-07"), (events.FED, "2026-12-10"),
        ("US CPI inflation (November)", "2026-12-11")]
    assert up[0]["when"] == "Fri 04 Dec 19:00" and up[1]["when"] == "Thu 10 Dec 00:30"
    assert all(datetime.fromisoformat(u["at"]) > now for u in up)
    assert events.RBI not in [u["name"] for u in up]  # already out
    us = events.upcoming(NYSE, "US", now.astimezone(ET))
    assert (us[0]["name"], us[0]["session"], us[0]["when"]) == ("US jobs report (November)", "2026-12-04", "Fri 04 Dec 08:30")


def test_coverage_warns_before_the_dates_run_out():
    status, detail = events.coverage(date(2026, 12, 4))
    assert status == "ok" and "RBI policy to 2027-02-05" in detail
    status, detail = events.coverage(date(2027, 1, 20))
    assert status == "warn" and "RBI" in detail and "events.py" in detail and "Fed" not in detail.split(".")[0]


def test_nse_holiday_check_asks_for_next_years_list_in_december(monkeypatch):
    monkeypatch.setattr(base, "NSE_HOLIDAYS", {"2026-12-25", "2027-01-26"})
    assert base.nse_holidays_on_file(date(2026, 12, 4))[0] == "warn"
    assert base.nse_holidays_on_file(date(2026, 11, 4))[0] == "ok"
    monkeypatch.setattr(base, "NSE_HOLIDAYS", {f"2027-0{m}-1{m}" for m in range(1, 8)})
    assert base.nse_holidays_on_file(date(2026, 12, 4)) == ("ok", "NSE holidays on file for 2026 and 2027")
