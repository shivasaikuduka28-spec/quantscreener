"""The search for a reason: what is worth one, what is kept, and what is remembered."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from quantscreener.config import Settings
from quantscreener.data.base import IST, NSE
from quantscreener.news.context import NEWS_DAYS, Context
from quantscreener.news.engine import NewsEngine
from quantscreener.news.lookup import INDEX, Lookup, Move, quoted, says_why
from quantscreener.storage import Store

PRIVATE = ["AXISBANK", "HDFCBANK", "ICICIBANK", "KOTAKBANK", "YESBANK", "RBLBANK"]
STATE = ["SBIN", "PNB", "CANBK", "UNIONBANK", "BANKINDIA"]
SECTORS = {**{s: "Financial Services" for s in PRIVATE + STATE}, "TCS": "Information Technology"}
KINDS = {**{s: "Private banks" for s in PRIVATE}, **{s: "State-run banks" for s in STATE}, "TCS": "Information Technology"}
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=IST)  # a Saturday
DAYS = [x for x in (date(2026, 12, 1) + timedelta(days=i) for i in range(18)) if x.weekday() < 5]


class Cal:
    tz, open, close = IST, NSE.open, NSE.close

    def now(self):
        return NOW


def prices(**moves):
    """Flat prices but for {symbol: {day: move}}."""
    r = pd.DataFrame(0.0, index=DAYS, columns=list(SECTORS))
    for s, by_day in moves.items():
        for d, x in by_day.items():
            r.loc[date.fromisoformat(d), s] = x
    return 100 * (1 + r).cumprod()


@pytest.fixture
def look(tmp_path, monkeypatch):
    m = SimpleNamespace(id="IN", cal=Cal(), universe=SECTORS, names={}, name="India", currency="INR")
    store = Store(str(tmp_path / "t.db"))
    news = NewsEngine(Settings(_env_file=None), None, store, m)
    asked, answers = [], {}

    def search(query, after, before):
        asked.append((query, after, before))
        got = next((v for k, v in answers.items() if k in query.lower()), [])
        if isinstance(got, Exception):
            raise got
        return [{"title": t, "summary": "", "link": None, "source": "Google News: search", "published": datetime.fromisoformat(at + ":00+05:30")} for at, t in got]

    news.search = search
    ctx = Context(news, store, m, None)
    lk = Lookup(news, ctx, store, m)
    lk.asked, lk.answers = asked, answers
    return lk


FLAT = pd.Series(100.0, index=pd.DatetimeIndex(pd.to_datetime(DAYS)).tz_localize(IST))


def run(lk, closes, n=16, followed=(), index=FLAT, now=NOW):
    return lk.run(closes, index, SECTORS, KINDS, set(followed), now, n)


def test_a_move_of_its_own_is_looked_up_and_its_reason_kept(look):
    closes = prices(AXISBANK={"2026-12-18": -0.03}, **{s: {"2026-12-18": 0.001} for s in PRIVATE[1:]})
    look.answers["axis bank"] = [
        ("2026-12-18T11:00", "Axis Bank shares fall 3% after Bain Capital sells stake - Mint"),
        ("2026-12-18T12:00", "Axis Bank share price today live updates - Upstox"),                  # a ticker page
        ("2026-12-18T12:30", "Nifty Bank ends lower; Axis Bank among top losers - Axis Securities"),
        ("2026-12-18T13:00", "HDFC Bank shares rise 3% on loan growth - Mint"),                     # another company
        ("2026-12-18T14:00", "Axis Bank shares jump 4% on upbeat guidance - Mint"),                 # the other way
        ("2026-12-16T11:00", "Axis Bank shares fall 2% after RBI order - Mint"),                    # another day
        ("2026-12-18T15:00", "Axis Bank opens festive exhibition - Mint")]                          # no reason
    got = run(look, closes)
    assert got == {"wanted": 1, "searched": 1, "failed": 0, "found": 1}
    q, after, before = look.asked[0]
    assert '"axis bank"' in q and after <= date(2026, 12, 16) and before >= date(2026, 12, 19)
    days = look.context.on_big_days({"AXISBANK": [("2026-12-17", "2026-12-18", -1)]}, SECTORS)["AXISBANK"]["2026-12-18"]
    assert [e["title"].split(" - ")[0] for e in days] == ["Axis Bank shares fall 3% after Bain Capital sells stake"]
    assert run(look, closes) == {"wanted": 0, "searched": 0, "failed": 0, "found": 0} and len(look.asked) == 1  # explained now


def test_a_search_in_vain_is_remembered_and_said(look):
    closes = prices(AXISBANK={"2026-12-18": -0.03})
    assert run(look, closes)["found"] == 0 and look.nothing_found() == {"AXISBANK": {"2026-12-18"}}
    run(look, closes)
    assert len(look.asked) == 1


def test_a_day_still_going_on_is_searched_again(look):
    closes, at = prices(AXISBANK={"2026-12-18": -0.03}), lambda h, m=0: datetime(2026, 12, 18, h, m, tzinfo=IST)
    for now, n in ((at(11), 1), (at(12), 1), (at(13, 5), 2), (at(21), 3), (at(23, 30), 3), (NOW, 3)):  # two hours apart, until the papers are done with the day
        run(look, closes, now=now)
        assert len(look.asked) == n, now


def test_a_refused_search_is_tried_again(look):
    closes = prices(AXISBANK={"2026-12-18": -0.03})
    look.answers["axis bank"] = RuntimeError("429")
    assert run(look, closes)["failed"] == 1 and look.searched() == {}
    many = prices(**{s: {"2026-12-17": (-1) ** i * 0.05, "2026-12-18": (-1) ** i * -0.06} for i, s in enumerate(PRIVATE + STATE)})
    look.answers[""] = RuntimeError("429")
    look.asked.clear()
    got = run(look, many, n=60)
    assert got["failed"] == len(look.asked) == 4 and got["searched"] == 0  # the first batch refused: the rest is left for later


def test_what_moved_with_its_kind_needs_the_sector_s_reason_not_its_own(look):
    """14 December 2026: every state-run bank fell with the pension ruling."""
    closes = prices(**{s: {"2026-12-14": -0.03 - 0.001 * i} for i, s in enumerate(STATE)})
    look.answers["psu bank"] = [("2026-12-14T13:50", "SBI, PNB: Nifty PSU Bank falls 3% after SC revises pension norms - Upstox"),
                                ("2026-12-14T14:50", "Nifty PSU Bank falls 3% - Upstox")]  # the move alone is known already
    got = run(look, closes)
    assert got["wanted"] == 1 and got["found"] == 1 and "PSU bank" in look.asked[0][0]
    on = look.context.on_big_days({"PNB": [("2026-12-11", "2026-12-14", -1)]}, SECTORS)["PNB"]["2026-12-14"]
    assert [e["kind"] for e in on] == ["sector"] and "pension" in on[0]["title"]
    assert run(look, closes)["wanted"] == 0


def test_only_days_the_page_has_news_for_are_searched(look):
    """23 November's reason was found, and stored, and never shown: the page looked back thirty days, the search further."""
    closes, late = prices(TCS={"2026-12-02": -0.05, "2026-12-10": -0.05}), NOW + timedelta(days=NEWS_DAYS - 16)      # 9 January
    look.answers["tcs"] = [("2026-12-02T12:00", "TCS shares fall 5% after client exit - Mint"), ("2026-12-10T12:00", "TCS shares fall 5% after client exit in Europe - Mint")]
    look.context.m.cal.now = lambda: late
    assert [x.day for x in look.wanted(closes, FLAT, SECTORS, KINDS, set(), late)] == ["2026-12-10"]
    assert run(look, closes, now=late)["found"] == 1
    assert list(look.context.on_big_days({"TCS": [("2026-12-09", "2026-12-10", -1)]}, SECTORS)["TCS"]) == ["2026-12-10"]


def test_a_timed_story_of_the_evening_before_is_about_that_evening(look):
    mv = Move("BANKINDIA", "2026-12-04", "2026-12-07", 1, 0.04, 0.047)
    at = lambda s, t: {"title": t, "summary": "", "link": None, "source": "Google News: search", "published": datetime.fromisoformat(s + ":00+05:30")}
    assert look.choose(mv, [at("2026-12-04T15:31", "Bank of India Share Price Jumps Nearly 5% as PSU Bank Stocks Rally - Mint")], SECTORS) == []
    assert look.choose(mv, [at("2026-12-07T11:31", "Bank of India shares rise 4% ahead of board meeting on fund raising - Business Today")], SECTORS)


def test_the_index_is_explained_too(look):
    idx = FLAT.copy()
    idx[idx.index >= pd.Timestamp("2026-12-16", tz=IST)] = 99.0
    look.answers["sensex"] = [("2026-12-16T16:10", "Sensex plunges 900 points as US Fed signals fewer rate cuts - Mint"), ("2026-12-16T16:20", "Sensex plunges 900 points - Mint")]
    got = run(look, prices(), index=idx)
    assert got["wanted"] == 1 and look.context.market_days([("2026-12-15", "2026-12-16", -1)])["2026-12-16"]["title"].startswith("Sensex plunges 900 points as US Fed")
    assert look.searched() == {f"{INDEX} 2026-12-16": NOW.isoformat()}


def test_the_most_useful_searches_come_first(look):
    closes = prices(AXISBANK={"2026-12-04": -0.05, "2026-12-18": -0.03}, SBIN={"2026-12-10": 0.012}, TCS={"2026-12-18": 0.06})
    want = look.wanted(closes, FLAT, SECTORS, KINDS, {"SBIN"}, NOW)
    assert [(x.what, x.day) for x in want] == [("SBIN", "2026-12-10"), ("TCS", "2026-12-18"), ("AXISBANK", "2026-12-18"), ("AXISBANK", "2026-12-04")]  # a followed stock's smaller move first
    assert look.wanted(closes.iloc[:1], FLAT, SECTORS, KINDS, set(), NOW) == [] and np.isfinite(closes.to_numpy()).all()


def story(title, at="2026-12-18T11:00:00+05:30"):
    return {"title": title, "summary": "", "link": None, "source": "Google News: search", "published": datetime.fromisoformat(at)}


def chosen(look, mv, *stories):
    return [x["title"].rsplit(" - ", 1)[0] for x in look.choose(mv, [x if isinstance(x, dict) else story(x) for x in stories], SECTORS)]


FELL = Move("AXISBANK", "2026-12-17", "2026-12-18", -1, -0.03)


@pytest.mark.parametrize("title", [
    "Axis Bank Share Price Target 2030: Fall After Results Explained - Univest",               # written to be found
    "Axis Bank Q2FY27 Results: Net profit falls to Rs 5,000 crore - scanx.trade",               # last quarter's, under today's date
    "Axis Bank shares fall 3% - The Economic Times",                                             # the move alone is known already
    "Axis Bank shares fall 30% in six months as growth slows - Mint",                            # another period's move
    "Axis Bank shares may fall 40% as deposits dry up, says CLSA - Mint",
    "Bernstein upgrades Axis Bank, raises target price - Mint",                                  # good news on a bad day
    "Axis Bank wins large government contract - Business Standard",
    "Sansera promoters sell stake for Rs 1,660 crore; Axis Bank, SBI among buyers - Mint",       # another company's news
    "Sprng taps Axis Bank for Rs 14,000 crore acquisition loan - The Economic Times",
    "Axis Bank stake sale rumours swirl - My Trading Blog",                                      # not a newsroom, and no move
    "Why are Axis Bank shares falling today? - My Trading Blog",
    "Axis Bank Issues Notice on Unclaimed Dividend; Shares Fall 3% - HDFC Sky",                  # a cause that isn't one
    "Police bust fake Axis Bank loan fraud - Mint",
    "Axis Bank opens festive exhibition - Mint",
    "Axis Bank to announce Q3 results on January 16 - Mint",                                     # a date in the diary
    "Axis Bank share price target raised to Rs 1,600 by Citi - Mint",                            # good news again
    "Should you buy Axis Bank shares amid stake sale talk? - Mint",
])
def test_what_is_not_a_reason(look, title):
    assert chosen(look, FELL, title) == []


@pytest.mark.parametrize("title", [
    "Axis Bank shares fall 3% after Bain Capital sells stake - My Trading Blog",                 # says the move and its cause
    "Axis Bank slides 3% as margin worries mount - Mint",
    "Why are Axis Bank shares falling today? - The Economic Times",                              # the article says why
    "Citi downgrades Axis Bank on margins - Reuters",
    "Axis Bank gets tax demand of Rs 900 crore - Moneycontrol.com",
    "Axis Bank suspends Kenya app after unauthorised access attempt - ETLegalWorld",
    "Axis Bank target price cut to Rs 1,200 at Citi - Mint",
])
def test_what_is_a_reason(look, title):
    assert len(chosen(look, FELL, title)) == 1


def test_a_sector_s_reason_is_about_that_day(look):
    rose = Move("PSU banks", "2026-12-08", "2026-12-09", 1, 0.018)
    at = lambda t: story(t, "2026-12-09T11:00:00+05:30")
    assert chosen(look, rose, at("PSU bank stocks beat private lenders, surge up to 27% in one month as rates rise - The Economic Times"),
                  at("PSU bank stocks jump 14% after a record quarter - Mint"), at("PSU bank stocks rise 2% as RBI eases rules - Mint")) == ["PSU bank stocks rise 2% as RBI eases rules"]


def test_a_cause_goes_before_an_event_and_a_story_counts_once(look):
    assert chosen(look, FELL, "Axis Bank gets tax demand of Rs 900 crore - Moneycontrol.com", "Axis Bank shares fall 3% after tax demand - My Trading Blog",
                  "Axis Bank shares fall 3% after tax demand - Mint", "Axis Bank slides 3% as margin worries mount - Mint", "Citi downgrades Axis Bank on margins - Reuters") == [
        "Axis Bank shares fall 3% after tax demand", "Axis Bank slides 3% as margin worries mount", "Axis Bank gets tax demand of Rs 900 crore"]


def test_google_gives_old_stories_only_a_date(look):
    """A stamp of 8:00 GMT is midnight in California: in India the story came out between 13:30 that day and 13:30 the next."""
    fell, rose = "Axis Bank shares fall 3% after rating cut - Mint", "Axis Bank shares rise 3% after rating cut is withdrawn - Mint"
    stamped = lambda t, d: story(t, f"2026-12-{d}T13:30:00+05:30")
    alone, after_a_rise = FELL._replace(prior=0.0), FELL._replace(prior=0.02)
    assert chosen(look, alone, stamped(fell, 18)) and chosen(look, after_a_rise, stamped(fell, 17))
    got = look.choose(after_a_rise, [stamped(fell, 17)], SECTORS)[0]["published"]
    assert got == datetime(2026, 12, 18, 9, 15, tzinfo=IST)                                     # so that it is read as that day's news later on
    assert not chosen(look, after_a_rise, stamped(rose, 17)) and not chosen(look, after_a_rise, stamped(fell, 16))
    assert not chosen(look, FELL._replace(prior=-0.03), stamped(fell, 17))                      # the day before fell as much: its story, more likely
    assert chosen(look, FELL._replace(prior=-0.011), stamped(fell, 17))                         # "3%" fits this day better
    assert not chosen(look, FELL._replace(size=-0.012, later=-0.03), stamped(fell, 18))         # and here the next one
    assert not chosen(look, after_a_rise, stamped("Axis Bank gets tax demand - Mint", 17))      # nothing in it says which day


def test_another_country_s_banks(look):
    banks = Move("banks", "2026-12-17", "2026-12-18", -1, -0.02)
    assert chosen(look, banks, "Bank stocks pull the GSE financial index down 2% as cocoa rises - 3News", "US bank stocks tumble as credit worries spread - Reuters",
                  "Bank stocks tumble as RBI tightens lending rules - Kotak Neo") == ["Bank stocks tumble as RBI tightens lending rules"]


def test_reading_a_headline():
    assert quoted("Axis Bank falls 5% after a 20% rally") == 0.05 and quoted("Axis Bank falls after a 20% rally") is None
    assert says_why("Axis Bank falls on weak margins", -1) and says_why("Margin worries drag Axis Bank shares", -1) and not says_why("On weak margins, Axis Bank falls", -1)
