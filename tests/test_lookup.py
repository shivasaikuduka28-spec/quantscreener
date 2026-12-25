"""The search for a reason: what is worth one, what is kept, and what is remembered."""
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from quantscreener.config import Settings
from quantscreener.data.base import IST, NSE
from quantscreener.news.context import Context
from quantscreener.news.engine import NewsEngine
from quantscreener.news.lookup import INDEX, Lookup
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
    assert run(look, many, n=60)["failed"] == len(look.asked) == 8  # the first batch refused: the rest is left for later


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
    assert [(w, d) for w, _, d, _ in want] == [("SBIN", "2026-12-10"), ("TCS", "2026-12-18"), ("AXISBANK", "2026-12-18"), ("AXISBANK", "2026-12-04")]  # a followed stock's smaller move first
    assert look.wanted(closes.iloc[:1], FLAT, SECTORS, KINDS, set(), NOW) == [] and np.isfinite(closes.to_numpy()).all()
