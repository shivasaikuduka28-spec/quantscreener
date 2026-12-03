from datetime import date

from quantscreener.data.base import is_trading_day, next_trading_days, next_weekly_expiry
from quantscreener.news.engine import lexicon_sentiment, match_symbols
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
