"""News: an honest market brief, a budget no task can use up alone, and only alerts worth sending."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quantscreener import alerts
from quantscreener.config import Settings
from quantscreener.data.base import IST, NSE, now_ist
from quantscreener.equity.review import ValuationReviewer
from quantscreener.llm.client import LLM
from quantscreener.news.context import Context
from quantscreener.news.engine import NewsEngine
from quantscreener.storage import Store

M = SimpleNamespace(id="IN", cal=NSE, universe={"SBIN": "Financial Services", "TCS": "IT"}, names={}, name="India", currency="INR")


class Grok:
    """Answers with `says`, or not at all."""
    has_grok, has_claude, available, says = True, False, True, None

    def __init__(self):
        self.asked, self.off = 0, None

    def task(self, *a):
        import contextlib
        return contextlib.nullcontext()

    def grok(self, *a, **k):
        self.asked += 1
        return self.says

    def outage(self, provider):
        return self.off


def engine(store, llm, now):
    n = NewsEngine(Settings(_env_file=None), llm, store, M)
    n._fetch_feed = lambda *a: []
    n._now = lambda: now
    return n


def at(d, h, m=0):
    return datetime(2026, 12, d, h, m, tzinfo=IST)


def test_a_brief_keeps_the_time_it_was_written(tmp_path):
    """A refused call used to stamp the old text with the new time: a brief about the 22nd was shown as today's on the 25th."""
    store, llm = Store(str(tmp_path / "t.db")), Grok()
    llm.says = "Banks led."
    n = engine(store, llm, at(22, 8, 10))
    assert n.refresh()["brief"]["text"] == "Banks led." and llm.asked == 1
    n._now = lambda: at(22, 11)
    assert n.refresh()["brief"]["at"] == at(22, 8, 10).isoformat() and llm.asked == 1  # one a session
    llm.says = None
    n2 = engine(store, llm, at(23, 8, 10))
    snap = n2.refresh()
    assert llm.asked == 2 and snap["brief"] is None and "before the open" in snap["no_brief"]  # yesterday's is not passed off as today's
    n2._now = lambda: at(23, 8, 40)
    n2.refresh()
    assert llm.asked == 2  # tried half an hour ago
    llm.off = {"reason": "the account is out of credit"}
    n2._now = lambda: at(23, 9, 30)
    assert "out of credit" in n2.refresh()["no_brief"] and llm.asked == 3


def test_no_brief_outside_the_session(tmp_path):
    for i, now in enumerate((at(22, 7, 50), at(22, 15, 31), at(25, 10), at(26, 10))):  # early, after the close, Christmas, Saturday
        llm = Grok()
        engine(Store(str(tmp_path / f"{i}.db")), llm, now).refresh()
        assert llm.asked == 0, now


def test_briefs_with_an_untrue_date_are_dropped(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.put("news_brief:IN", {"at": at(25, 10, 48).isoformat(), "text": "Nifty on 22 December …", "by": "grok"})  # as saved before
    assert engine(store, Grok(), at(25, 11)).refresh()["brief"] is None


def test_no_task_uses_up_the_budget_alone(tmp_path):
    """Two briefs and a review used to spend the whole day's budget, and no headline was read."""
    st = Store(str(tmp_path / "t.db"))
    llm = LLM(Settings(_env_file=None, xai_api_key="k", llm_daily_budget_usd=1.0, llm_max_calls_per_hour=100), st)

    def may(task):
        with llm.task(task, "IN"):
            return llm._allow()

    def spend(task, usd):
        with llm.task(task, "IN"):
            llm._record("xai", "grok", usd, "estimate", {})
    spend("valuation review", 0.26)
    assert not may("valuation review") and "valuation review" in llm.blocked and may("market brief")
    spend("market brief", 0.23)
    assert may("market brief")
    spend("market brief", 0.23)
    assert not may("market brief") and may("news scoring") and may("analyst report")
    spend("news scoring", 0.30)
    assert not may("news scoring") and "daily budget" in llm.blocked


def test_an_outage_dates_from_the_first_refused_call(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    t0 = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
    for h, ok in ((0, False), (1, True), (20, False), (21, False)):
        st.log_llm({"ts": (t0 + timedelta(hours=h)).isoformat(), "provider": "xai", "ok": ok})
    llm = LLM(Settings(_env_file=None, xai_api_key="k"), st)
    llm._refused("xai", 402)
    assert llm.outages()[0]["since"] == (t0 + timedelta(hours=20)).isoformat()


def _it(title, by="lexicon", syms=(), s=0.7, impact=1.0, **kw):
    return {"id": title[:12], "title": title, "source": "x", "published": now_ist().isoformat(), "sentiment": s, "impact": impact,
            "symbols": list(syms), "scored_by": by, **kw}


@pytest.mark.parametrize("title,s", [("Toyota Car Sales Fall For Tenth Month as China Slump Worsens", -.7), ("Inflation eases, as ZiG & US dollar rates moderate", .8),
                                     ("Rupee likely to hover near 92-94/$ as dollar stays firm: UBI", .7), ("Japan's Nikkei falls as tech stocks mirror Wall Street losses", -.8)])
def test_the_word_lists_send_no_market_wide_alerts(title, s):
    """All of these went out as "high-impact news" in December."""
    assert alerts.news_alerts({"items": [_it(title, s=s)]}, Settings(_env_file=None), M, {"SBIN"}) == []


def test_an_alert_names_only_the_stocks_that_moved():
    it = _it("Why SBI, TCS shares fall up to 10% today", syms=["SBIN", "TCS"], s=-.8)
    send = lambda moves: [a[2] for a in alerts.news_alerts({"items": [it]}, Settings(_env_file=None), M, {"SBIN", "TCS"}, moves)]
    assert send(None) == ["India: bad news for SBIN, TCS"]
    assert send({"SBIN": .01, "TCS": .10}) == ["India: bad news for TCS"] and send({"SBIN": .01, "TCS": .01}) == []


def test_alerts_without_an_ai_are_about_followed_stocks_only():
    send = lambda *items: alerts.news_alerts({"items": list(items)}, Settings(_env_file=None), M, {"SBIN"})
    (_, kind, title, body, _, payload), = send(_it("SBI fined, penalty of Rs 2 crore by RBI", syms=["SBIN"], s=-.6))
    assert kind == "news" and title == "India: bad news for SBIN" and "penalty" in body and payload["symbol"] == "SBIN"
    assert send(_it("TCS shares crash 8% after profit warning", syms=["TCS"], s=-.9)) == []         # nobody was told to buy it
    assert send(_it("GAIL, SBI, HAL: best PSU stocks to buy before Budget", syms=["SBIN"], s=.8)) == []  # a broker's list
    assert send(_it("SBI shares down 13% YTD; what does 2027 hold?", syms=["SBIN"], s=-.8)) == []
    (_, _, title, *_), = send(_it("RBI cuts repo rate by 50 bps", by="grok", s=.9))                 # an AI says it matters to the market
    assert "high-impact positive" in title


def test_one_story_is_one_alert_a_day():
    """On 28 December 2026 three versions of one report on a bank's data breach were three alerts."""
    a, b = (_it(t, syms=["SBIN"], s=-.6) for t in ("SBI shares fall 5% after cyber incident; bank flags data breach", "Data breach: SBI shares fall 5% after cyber incident"))
    send = lambda items, **kw: alerts.news_alerts({"items": items}, Settings(_env_file=None), M, {"SBIN", "TCS"}, **kw)
    (*_, payload), = send([a, b])
    assert payload["said"] == ["SBIN-1"] and send([b], said=payload["said"]) == []
    assert [x[2] for x in send([_it("SBI shares surge 5% on record profit", syms=["SBIN"])], said=payload["said"])] == ["India: good news for SBIN"]  # the other way
    assert [x[2] for x in send([_it("SBI, TCS shares fall 5%", syms=["SBIN", "TCS"], s=-.8)], said=payload["said"])] == ["India: bad news for TCS"]
    ai = [_it(f"SBI hit by breach {k}", by="grok", syms=["SBIN"], s=-.9) for k in (1, 2)]
    assert len(send(ai)) == 1 and send(ai, said=payload["said"]) == [] and len(send([_it(f"RBI cuts rates {k}", by="grok", s=.9) for k in (1, 2)])) == 2


def test_a_sector_s_day_is_no_company_s_news(tmp_path):
    """Sent on 28 December 2026 as good news for two of the banks it names."""
    ctx = Context(engine(Store(str(tmp_path / "t.db")), None, at(28, 12)), None, M, None)
    about = lambda sym, it: ctx.own(sym, it, {"SBIN": "Financial Services", "PNB": "Financial Services", "TITAN": "Consumer Durables"})
    send = lambda title, *syms: [x[2] for x in alerts.news_alerts({"items": [_it(title, syms=syms)]}, Settings(_env_file=None), M, set(syms), None, about)]
    assert send("PNB, SBI, IndusInd: Banking stocks remain under pressure – How did NIFTY Bank briefly recover on Dec 28?", "PNB", "SBIN") == []
    assert send("SBI shares jump 4% as PSU bank stocks rally", "SBIN") == ["India: good news for SBIN"]
    assert send("Punjab National Bank shares jump 4%", "PNB") == ["India: good news for PNB"]  # "bank" in a name is no sector


def test_only_news_an_ai_has_read_moves_the_forecast(tmp_path):
    n = engine(Store(str(tmp_path / "t.db")), None, at(22, 10))
    add = lambda k, by, s: n.items.__setitem__(k, {"id": k, "title": k, "published": at(22, 9), "sentiment": s, "impact": 1.0, "symbols": ["SBIN"], "scored_by": by})
    add("a", "lexicon", -.9)
    m = n.market_sentiment()
    assert m["score"] < 0 and m["tilt"] == 0 and n.symbol_sentiment("SBIN")["tilt"] == 0
    add("b", "grok", .8)
    add("c", "grok", .6)
    assert n.market_sentiment()["tilt"] == n.market_sentiment()["score"] > 0 and n.symbol_sentiment("SBIN")["tilt"] > 0


def test_reviews_go_to_followed_stocks_first(tmp_path):
    news = SimpleNamespace(items={"1": {"id": "1", "title": "x", "symbols": ["NEWS", "HELD"], "impact": .8, "published": at(22, 9)}})
    rv = ValuationReviewer(Grok(), Store(str(tmp_path / "t.db")), news, M, None)
    rows = [{"symbol": s} for s in ("TOP", "NEWS", "HELD", "BIG", "OWN")]
    shocks = {"BIG": {"z": -9.0, "kind": "drop", "date": "x"}, "OWN": {"z": 4.0, "kind": "jump", "date": "x"}}
    assert rv.pick(rows, shocks, at(22, 10)) == ["BIG", "OWN", "NEWS", "HELD"]
    assert rv.pick(rows, shocks, at(22, 10), followed={"OWN", "HELD"}) == ["OWN", "HELD", "BIG", "NEWS"]
