"""News and exchange filings behind a move, without an AI key."""
from datetime import datetime, timedelta

import pytest

from quantscreener.config import Settings
from quantscreener.data.base import IST
from quantscreener.markets import get_markets
from quantscreener.news.context import Context, about_groups, group_members, moved, news_of_the_day, own_news, says_why, tone
from quantscreener.news.names import names_for
from quantscreener.news.engine import impact_weight, lexicon_sentiment
from quantscreener.storage import Store

SECTORS = {"SBIN": "Financial Services", "PNB": "Financial Services", "HDFCBANK": "Financial Services", "TCS": "Information Technology", "ULTRACEMCO": "Construction Materials"}
NOW = datetime(2026, 12, 15, 8, 40, tzinfo=IST)


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    m = get_markets(Settings(synthetic=True, universe="SBIN,PNB,HDFCBANK,TCS,ULTRACEMCO"), "IN")["IN"]
    monkeypatch.setattr(m.cal, "now", lambda: NOW)
    calls = []

    class P:
        feed: list = []

        def filings(self, start, end):
            calls.append((start, end))
            return [f for f in self.feed if start.isoformat() <= f["time"][:10] <= end.isoformat()]
    c = Context(None, Store(str(tmp_path / "c.db")), m, P())
    c.calls, c.p = calls, c.fetch.__self__
    return c


def headline(ctx, title, hours=5, symbols=(), **kw):
    it = {"id": title[:40], "title": title, "published": NOW - timedelta(hours=hours), "source": "Test", "link": "http://x", "symbols": list(symbols),
          "sentiment": lexicon_sentiment(title), "impact": impact_weight(title), "scored_by": "lexicon", **kw}
    ctx.store.save_news(it, "IN")
    ctx._recent = None


def test_sector_headlines_reach_the_stocks_they_are_about(ctx):
    """14 December 2026: a ruling hit every state-run bank, and the app picked one of them the next morning."""
    headline(ctx, "NIFTY PSU Bank falls 3% after SC revises pension norms; Morgan Stanley flags risks", hours=19)
    bad = ctx.bad_news(list(SECTORS), SECTORS)
    assert set(bad) == {"SBIN", "PNB"} and bad["SBIN"]["sector"] == "PSU banks" and bad["SBIN"]["date"] == "2026-12-14"
    ev = ctx.events(list(SECTORS), SECTORS)
    assert ev["PNB"][0]["kind"] == "sector" and "HDFCBANK" not in ev
    # a stock's own clear headline outweighs its sector's, and a later turn ends the warning
    headline(ctx, "PNB shares surge as profit jumps 40%", hours=3, symbols=["PNB"])
    assert set(ctx.bad_news(list(SECTORS), SECTORS)) == {"SBIN"}
    headline(ctx, "Nifty PSU Bank surges, rebounds after five-session slide", hours=1)
    assert ctx.bad_news(list(SECTORS), SECTORS) == {}


def test_bad_events_count_even_when_worded_mildly(ctx):
    headline(ctx, "SEBI bans TCS unit from advisory work", symbols=["TCS"])
    headline(ctx, "UltraTech Cement shares rise 1%", symbols=["ULTRACEMCO"])
    assert set(ctx.bad_news(list(SECTORS), SECTORS)) == {"TCS"}
    headline(ctx, "HDFC Bank hit by fraud probe", hours=24 * 4, symbols=["HDFCBANK"])  # older than three days
    assert "HDFCBANK" not in ctx.bad_news(list(SECTORS), SECTORS) and ctx.events(["HDFCBANK"], SECTORS)["HDFCBANK"]


def test_a_market_report_or_a_memory_is_no_warning(ctx):
    """24 December 2026: a market report put a caution on every consumer goods stock, and a founder who "recalls" her first loan one on her bank."""
    who = {**SECTORS, "HINDUNILVR": "Fast Moving Consumer Goods"}
    ctx.m.universe["HINDUNILVR"] = "Fast Moving Consumer Goods"
    headline(ctx, "Markets tank on selling in FMCG stocks; Sensex slumps 786 pts")
    headline(ctx, "FMCG stocks slump up to 5% on Friday")  # the price says that already
    headline(ctx, "'The first bank to bet on me was HDFC Bank': founder recalls first loan at 18 as company lists", symbols=["HDFCBANK"])
    assert ctx.bad_news(list(who), who) == {}
    assert ctx.events(["HINDUNILVR"], who)["HINDUNILVR"]  # still shown as background to a move
    headline(ctx, "FMCG stocks slump 3% after GST is raised on packaged food", hours=1)
    assert set(ctx.bad_news(list(who), who)) == {"HINDUNILVR"}


def test_a_sector_is_warned_about_a_cause_not_about_a_fall(ctx):
    """24 December 2026: a price report kept 17 IT stocks off the picks; days before, two reports that said why PSU banks fell were ignored."""
    who = {**SECTORS, "COFORGE": "Information Technology"}
    ctx.m.universe["COFORGE"] = "Information Technology"
    headline(ctx, "Nifty IT Falls Over 2% as Coforge, Tech Mahindra and Persistent Systems Lead Selloff Despite Global Tech Rally - Kotak Neo")
    headline(ctx, "Nifty PSU Bank Falls Over 3% as Bank of Maharashtra, SBI, PNB and Other State-Owned Lenders Decline - Kotak Neo")
    assert ctx.bad_news(list(who), who) == {}
    headline(ctx, "Cyber fears, credit worries drag PSB shares lower; PSU Bank index falls", hours=4)
    assert set(ctx.bad_news(list(who), who)) == {"SBIN", "PNB"}
    headline(ctx, "SBI, BOB, BOI: Is the rally in PSU Banks over? Here's what analysts say", hours=3)
    headline(ctx, "PSU bank stocks up 24% since September", hours=3)
    assert set(ctx.bad_news(list(who), who)) == {"SBIN", "PNB"}  # neither is good news of the day
    headline(ctx, "Bill to raise the foreign limit lifts PSU bank stocks", hours=2)
    assert ctx.bad_news(list(who), who) == {}
    headline(ctx, "Maharashtra farm relief package, pension liabilities hit PSU bank stocks", hours=1)
    assert set(ctx.bad_news(list(who), who)) == {"SBIN", "PNB"}


def test_whether_a_headline_says_why():
    for t in ("Solar Stocks Under Pressure: Waaree, Premier Energies Shares Fall As Module Prices Sink", "Mphasis shares fall 4% after ₹5,545 crore worth of shares change hands",
              "PNB, SBI, other PSU bank shares fall up to 4.5% as SC revises pension norms of retired govt bank officials - Moneycontrol.com", "Bank Stocks Rally as RBI Hikes Repo Rate by 50 BPS",
              "Bank of Maharashtra leads PSU bank sell-off as drought puts farm loan books under scanner", "GAIL (India) shares crash 7% as JPMorgan questions valuation upside: What should investors watch?",
              "Bank of India shares rise 4% ahead of board meeting to consider raising of funds", "PSU banks slide as SBI falls 3% after pension ruling"):
        assert says_why(t), t
    for t in ("Bank of India Share Price Jumps Nearly 5% as PSU Bank Stocks Rally - Equitypandit", "PSU bank stocks tumble up to 5% after five-day rally, Nifty PSU Bank index crashes 3.2%",
              "ITC shares fall 2.44% to settle at Rs 296.50 on NSE", "Yes Bank Shares Climb 5% After Touching Rs 18.60 High", "Bosch share price slips 11% on huge volume after 34% rally in one month",
              "Poonawalla Fincorp shares gain 3%, hit 52-week high in weak market", "IndusInd Bank shares surge 8.5%, head for best week in over a year", "IT stocks fall amid global tech... - Moneycontrol.com",
              "UltraTech Cement Shares Fall Over 1% Amid Broad Market Weakness", "Nifty PSU Bank Recovers After Falling 5% in Five Sessions; SBI, Union Bank Shares Rise"):
        assert not says_why(t), t
    assert says_why("Metal stocks drag index lower") and not says_why("Metal stocks drag index lower", sector=True)  # it says who, not why


def test_what_a_headline_means():
    assert tone({"title": "Maruti recalls 9,125 cars over a seat belt fault"}) == tone({"title": "Lupin recalls over 7,000 bottles of a generic drug"}) == -1
    assert tone({"title": "Uday Kotak recalls the 2008 crisis"}) == 0 and tone({"title": "FMCG stocks slump up to 5%"}, group=True) == -1
    """Real headlines of December 2026, and a few made up for the awkward cases."""
    t = lambda x, **kw: tone({"title": x, **kw})
    assert t("Nifty PSU Bank index slides over 2%, PNB down 4%: What's behind the fall?") == -1
    assert t("Nifty PSU Bank Recovers After Falling 5% in Five Sessions; SBI, Bank of India, Union Bank Shares Rise - Kotak Neo") == 1
    assert t("Infosys cuts guidance, shares tank") == -1 and t("Dixon Technologies zooms 8% on Vivo deal") == 1
    assert t("Fraud case: court gives clean chit to officials") == t("ITC shares crash 12% ex-demerger") == t("UltraTech Cement shares rise 1%") == 0
    assert t("Company expects a hard year", sentiment=-.6, impact=.9, scored_by="lexicon") == 0  # counting words is not enough
    assert t("Company expects a hard year", sentiment=-.6, impact=.9, scored_by="grok-4.7") == -1
    # a bank's economists, market reports and lists of tips are not news about the company
    for x in ("More EMI Pain Ahead? Axis Bank Expects RBI To Hike Rates By Another 50 Bps - NDTV Profit", "India's GDP growth seen at 8.1% in Q2: SBI report - bfsi.economictimes.indiatimes.com",
              "Closing Bell: Sensex ends 370 pts higher; Sun Pharma jumps 4%, SBI 2%", "Emkay's top stock picks for 2027: HDFC Bank, Adani Ports, 9 others with up to 37% upside potential"):
        assert not own_news(x, financial=True)
    assert own_news("RBI imposes Rs 2 crore penalty on Axis Bank", True) and own_news("SBI shares fall 4% as Supreme Court revises pension norms", True)
    assert own_news("Weak rupee to lift TCS margins this year", False)


def test_groups():
    assert about_groups("Banking stocks slip as RBI tightens norms") == ["banks"] and about_groups("ITC shares rise") == []
    assert about_groups("Karnataka Bank shares jump 8%") == about_groups("Tata Steel shares surge") == about_groups("RBI fines three co-operative banks") == []
    without = lambda t: about_groups(names_for("IN").blank(t))  # a company's own name says nothing about its sector
    assert without("Adani Power stocks up") == [] and without("SBI, PNB: Nifty PSU Bank falls 3%") == ["PSU banks"]
    assert tone({"title": "RBI imposes penalty on private banks"}, group=True) == 0 and tone({"title": "IT stocks tumble on visa curbs"}, group=True) == -1
    assert about_groups("PSU banks slide, bank stocks weak") == ["PSU banks"] and about_groups("IT stocks rally as rupee weakens") == ["IT companies"]
    g = group_members(SECTORS)
    assert g["PSU banks"] == {"SBIN", "PNB"} and g["IT companies"] == {"TCS"} and g["cement companies"] == {"ULTRACEMCO"}


def filing(sym, day, subject, text="", hour=17):
    return {"symbol": sym, "time": datetime(2026, 12, day, hour, 5, tzinfo=IST).isoformat(), "subject": subject, "text": text, "link": "http://nse"}


def test_filings_are_kept_when_they_matter(ctx):
    ctx.p.feed = [filing("SBIN", 11, "Analysts/Institutional Investor Meet/Con. Call Updates", "State Bank Of India has informed the Exchange about a meeting"),
                  filing("SBIN", 12, "Press Release", "State Bank Of India has informed the Exchange regarding a press release titled \"Pension provision\""),
                  filing("TCS", 14, "Copy of Newspaper Publication"), filing("TCS", 14, "General Updates", "Opened a new office lounge"),
                  filing("ULTRACEMCO", 14, "General Updates", "GST demand order of Rs 12 crore received"), filing("NOTOURS", 14, "Press Release", "x")]
    assert ctx.refresh(NOW) == 2 and ctx.calls[0][0].isoformat() == "2026-12-06"
    ev = ctx.events(list(SECTORS), SECTORS)
    assert set(ev) == {"SBIN", "ULTRACEMCO"} and ev["SBIN"][0]["title"].startswith('Press Release: A press release titled "Pension')
    n = len(ctx.calls)
    assert ctx.refresh(NOW + timedelta(minutes=10)) == 0 and len(ctx.calls) == n  # not every refresh
    ctx.p.feed.append(filing("TCS", 15, "Bagging/Receiving of orders/contracts", "TCS has informed the Exchange about an order", hour=9))
    assert ctx.refresh(NOW + timedelta(minutes=40)) == 1 and len(ctx.calls) == n + 1  # today only, nothing twice
    assert ctx.events(["TCS"], SECTORS)["TCS"][0]["kind"] == "filing"


def test_an_unreachable_exchange_is_tried_again_from_the_same_day(ctx):
    ctx.fetch = lambda a, b: None
    assert ctx.refresh(NOW) == 0 and ctx.filings().get("looked") is None
    ctx.p.feed = [filing("SBIN", 8, "Credit Rating", "Rating reaffirmed")]
    ctx.fetch = ctx.p.filings
    assert ctx.refresh(NOW + timedelta(minutes=1)) == 1


def test_events_since_a_purchase_and_no_kind_crowded_out(ctx):
    ctx.p.feed = [filing("SBIN", 10, "Press Release", "x")]
    ctx.refresh(NOW)
    for h in range(8):
        headline(ctx, f"SBI in focus today, note {h}", hours=h + 1, symbols=["SBIN"])
    ev = ctx.events(["SBIN"], SECTORS, n=3)["SBIN"]
    assert len(ev) == 3 and {e["kind"] for e in ev} == {"news", "filing"} and ev == sorted(ev, key=lambda e: e["when"], reverse=True)
    assert all(e["when"] >= "2026-12-14" for e in ctx.events(["SBIN"], SECTORS, {"SBIN": "2026-12-14"}, n=9)["SBIN"])


def test_one_story_in_several_papers_is_told_once(ctx):
    for h, t in ((9, "SBI to raise Rs 10,000 crore via bonds - Mint"), (8, "SBI to raise Rs 10,000 crore via bonds - The Economic Times"),
                 (7, "SBI cuts home loan rate"), (6, "SBI’s chairman steps down"), (5, "SBI's chairman steps down - Reuters")):
        headline(ctx, t, hours=h, symbols=["SBIN"])
    got = [e["title"] for e in ctx.events(["SBIN"], SECTORS, n=9)["SBIN"]]
    assert len(got) == 3 and len({t.split(" - ")[0].replace("’", "'") for t in got}) == 3


@pytest.mark.parametrize("title,ours", [
    ("iPhone 17 Pro At Rs 49,990? Check Reliance Digital Christmas Offer, Bank Discount And Exchange Bonus", False),  # both were shown as news about the company
    ("HDFC Bank, Maruti among 10 stocks with fresh ‘buy’ calls offering up to 36% upside", False),
    ("Best 10 bank stocks to buy: SBI, ICICI Bank, IDFC First Bank to Yes Bank", False),
    ("Angel One Promoter Eyes Rs 1,000-1,400 Crore Stake Sale To Fund Personal Commitments: Sources", True),
    ("Vedanta Aluminium ₹3,400 cr buyback: shares fall 3% from day's high; offer price, record date", True),
    ("Axis Bank launches offer for sale of its Max Life stake", True),
    ("Top gainers and losers, Dec 24: TechM drops 4%, HUL falls 3%, AEL, Grasim shares rise 1%; check list - Upstox", False),  # was "bad news" for Grasim
    ("Stocks in focus today: TCS, Infosys, Axis Bank and more", False),
    ("Grasim stock in focus after board clears fund raising", True),
])
def test_adverts_and_brokers_lists_are_not_company_news(title, ours):
    assert own_news(title) is ours


def test_a_headline_about_several_companies_must_say_the_same_of_each():
    t = lambda title, *symbols: tone({"title": title, "symbols": list(symbols)})
    assert t("TechM drops 4%, HUL falls 3%, Grasim shares rise 1%", "TECHM", "HINDUNILVR", "GRASIM") == 0
    assert t("Gold financiers under pressure: Muthoot Finance, Manappuram, IIFL fall up to 6%", "MUTHOOTFIN", "MANAPPURAM", "IIFL") == -1
    assert t("Tata Steel falls 4% as profit rises less than hoped", "TATASTEEL") == -1  # one company: what it did is said first


@pytest.mark.parametrize("title,sign", [
    # what a share did over months or a year, or could yet do, is no news of the day
    ("HDFC Bank down 13% YTD, set to snap 12-yr winning run; what does 2027 hold?", 0),
    ("RR Kabel shares fall 38% in 3 months - Is cable stock a value buy now? Choice sees 50% returns; check target price", 0),
    ("Gold financier stocks under pressure: Muthoot Finance, Manappuram, IIFL fall up to 35% in 2026; buy or sell?", 0),
    ("ITC Share Has Fallen 35% In Two Years, Can A Cigarette Earnings Recovery Finally Turn The Tide In 2027?", 0),
    ("717% rally in 5 yrs: Karur Vysya Bank stock in focus due mobile banking app services news - Here's what happened", 0),
    ("Reliance Industries stock falls 10% in a month; Will Venezuela oil deal revive investor interest? Buy?", 0),
    ("Angel One, Motilal, KFin rally up to 50% in Dec quarter; what charts say?", 0),
    ("Broadcom Stock Is Down 27% From Its High. History Says a $5,000 Investment Made Now Will Be Worth This Much by 2027.", 0),
    ("Netflix Stock Fell 33% in 2026. Is It Finally a Buy?", 0),
    ("3 reasons why Nvidia stock could rise 63.7% and beat the S&P 500 in 2027", 0),
    # the day's own move next to it still counts, and so does an event
    ("Bank of Maharashtra shares: Up 50% in 2026! Stock rises 5% after long-term consolidation; do you own?", 1),
    ("YES Bank shares surge 9.5% to over 2-month high, recover 34% from October lows to cross ₹20: What's behind the rally?", 1),
    ("KEC International shares rise 8% despite 57% fall in 2026 so far | What should investors do? Target, stop-loss", 1),
    ("Bosch share price slips 11% on huge volume after 34% rally in one month", -1),
    ("IIFL Finance share price crashes 13% to 6-month low on ₹9,292 crore tax penalty threat; key levels to watch", -1),
    ("City Union Bank Shares Crash 10% As RBI Tightens Gold Loan Rules, Triggering Biggest Fall In Over Three Years", -1),
    ("Kalyan Jewellers, PC Jeweller, Senco Gold: Why Jewellery Stocks Fall Up To 10% In Today's Trade", -1),
    ("PFE Down 5% on Soft 2027 Outlook, Expects $5B Hit From Patent Losses", -1),
    ("After 58% wealth erosion in 2026 YTD: BofA Securities downgrades PI Industries", -1),
    # what the business did over a quarter: that is how results are told
    ("Dabur net profit rises 12% in December quarter", 1), ("Maruti Suzuki sales fall 9% in December", -1),
])
def test_only_what_happened_today_is_the_day_s_news(title, sign):
    assert tone({"title": title, "symbols": ["X"]}) == sign


def test_a_move_the_stock_never_made_is_no_warning(ctx):
    """However a year's review is worded, its figures aren't the day's: the app knows what the price did."""
    bad = lambda **most: set(ctx.bad_news(list(SECTORS), SECTORS, moves=most or None))
    headline(ctx, "Wealth destroyers: TCS among large caps to plunge up to 40%", symbols=["TCS"])
    assert bad() == {"TCS"}                                           # without prices there is no telling
    assert bad(TCS=0.02) == set() and bad(TCS=0.14) == {"TCS"}
    headline(ctx, "HDFC Bank shares slip 3% on margin worries", symbols=["HDFCBANK"])
    headline(ctx, "UltraTech profit falls 45%, stock down 2%", symbols=["ULTRACEMCO"])          # a profit, not the price
    headline(ctx, "Promoter sells 30% stake in SBI Cards as shares slump", symbols=["SBIN"])
    headline(ctx, "PNB crashes 40% in biggest scandal: CBI raids offices over fraud", symbols=["PNB"])
    assert bad(**dict.fromkeys(SECTORS, 0.02)) == {"HDFCBANK", "ULTRACEMCO", "PNB"}
    it = {"title": "YES Bank shares surge 9.5% to over 2-month high, recover 34% from October lows to cross ₹20", "symbols": ["YESBANK"]}
    assert news_of_the_day(it, 0.096) == 1 and news_of_the_day(it, 0.01) == 0


def test_what_was_reported_on_a_stock_s_big_days(ctx):
    """The newest headlines rarely explain a fall of last week: each big day brings its own, and none that points the other way."""
    headline(ctx, "Nifty PSU Bank gains 2% as credit growth picks up", hours=5 * 24 - 8)                     # 10 December, 16:40: about that day
    headline(ctx, "PSU bank stocks recover 2% from lows as bond yields ease", hours=4 * 24 - 6)              # 11 December, 14:40
    headline(ctx, "PSU bank stocks slump 4% after pension ruling", hours=4 * 24 - 3)                         # 11 December, 11:40
    headline(ctx, "State Bank of India opens 40 branches", hours=4 * 24 - 4, symbols=["SBIN"])
    for h, t in enumerate(["SBI names new CFO", "SBI raises Rs 5,000 crore through bonds", "SBI ties up with a fintech", "SBI card fees go up"]):
        headline(ctx, t, hours=20 + h, symbols=["SBIN"])
    big = {"SBIN": [("2026-12-10", "2026-12-11", -1)]}
    day = [e["title"] for e in ctx.on_big_days(big, SECTORS)["SBIN"]["2026-12-11"]]
    assert day == ["PSU bank stocks slump 4% after pension ruling", "State Bank of India opens 40 branches"]  # the one with a cause first
    assert "2026-12-11" not in ctx.on_big_days({"TCS": [("2026-12-10", "2026-12-11", -1)]}, SECTORS).get("TCS", {})
    assert [e["title"] for e in ctx.on_big_days({"SBIN": [("2026-12-10", "2026-12-11", 1)]}, SECTORS)["SBIN"]["2026-12-11"]][0].startswith("PSU bank stocks recover 2%")
    headline(ctx, "Bank Nifty prediction: index crashes 1,000 points this week; check support, resistance levels", hours=1)  # a tip, not news
    assert not any("prediction" in e["title"] for e in ctx.events(["HDFCBANK"], SECTORS).get("HDFCBANK", []))


@pytest.mark.parametrize("title", [
    "PSU bank stocks beat others, surge up to 27% in one month",                 # a stretch of time
    "PSU bank index zooms 18% this year as credit grows",
    "PSU banks: Nifty PSU Bank fared best, gains 50% in 2026",
])
def test_a_month_or_a_year_does_not_explain_a_day(ctx, title):
    headline(ctx, title, hours=20)
    assert ctx.on_big_days({"SBIN": [("2026-12-11", "2026-12-14", 1)]}, SECTORS) == {}
    headline(ctx, "PSU banks rally 4%, their biggest gain in three years", hours=19)  # a day's story, whatever it is compared with
    assert len(ctx.on_big_days({"SBIN": [("2026-12-11", "2026-12-14", 1)]}, SECTORS)["SBIN"]["2026-12-14"]) == 1


def test_a_market_round_up_is_not_news_of_a_sector(ctx):
    headline(ctx, "Stock Market Live Updates: Sensex tumbles 376 points; FMCG, bank stocks slump 2%", hours=5)
    assert ctx.events(["HDFCBANK"], SECTORS) == {}
    headline(ctx, "Bank stocks slump 2% after RBI tightens provisioning", hours=5)
    assert [e["title"] for e in ctx.events(["HDFCBANK"], SECTORS)["HDFCBANK"]] == ["Bank stocks slump 2% after RBI tightens provisioning"]


def test_a_report_on_the_open_is_half_a_day_s_story(ctx):
    days = [("2026-12-11", "2026-12-14", -1)]
    headline(ctx, "Sensex slips marginally as crude rises - Mint", hours=22, source="Google News: Nifty/Sensex")
    assert ctx.market_days(days) == {}                                             # "marginally" isn't this day
    headline(ctx, "Nifty, Sensex open lower as crude surges above $90 - Mint", hours=22.5, source="Google News: Nifty/Sensex")
    assert "open lower" in ctx.market_days(days)["2026-12-14"]["title"]            # better than nothing
    headline(ctx, "Sensex falls 377 points as crude near $90 weighs - The Indian Awaaz", hours=15, source="Google News: Nifty/Sensex")
    assert "377 points" in ctx.market_days(days)["2026-12-14"]["title"]


def test_nothing_trades_overnight_in_india(ctx):
    """Bank of India, 4 December, 15:31: "Share Price Jumps Nearly 5%" is about that day, not the next session's rise."""
    big = {"SBIN": [("2026-12-11", "2026-12-14", 1)]}
    headline(ctx, "SBI Share Price Jumps Nearly 5% as PSU Bank Stocks Rally", hours=3 * 24 + 17, symbols=["SBIN"])   # 11 December, 15:40
    headline(ctx, "Cyber fears fade, SBI stock rises 3%", hours=24 + 12, symbols=["SBIN"])                           # Sunday
    assert ctx.on_big_days(big, SECTORS) == {}
    headline(ctx, "SBI wins Rs 5,000 crore defence pension mandate", hours=3 * 24 + 16, symbols=["SBIN"])            # an event, not a price: the next session's
    headline(ctx, "SBI shares rise 3% after pension mandate", hours=21, symbols=["SBIN"])                            # 14 December, 11:40
    got = [e["title"] for e in ctx.on_big_days(big, SECTORS)["SBIN"]["2026-12-14"]]
    assert got == ["SBI shares rise 3% after pension mandate", "SBI wins Rs 5,000 crore defence pension mandate"]
    on = lambda title, when: ctx._on({"when": when, "kind": "news", "title": title}, "2026-12-11", "2026-12-14")
    assert on("Infosys ADR shares fall 5% overnight after weak guidance", "2026-12-14T06:10:00+05:30")               # New York trades while Mumbai sleeps
    assert not on("Infosys shares fall 5% after weak guidance", "2026-12-14T06:10:00+05:30")
    ctx.m = get_markets(Settings(synthetic=True), "US")["US"]
    assert on("Micron shares jump 8% after earnings beat", "2026-12-11T16:20:00-05:00")                              # after hours, in New York


def test_why_the_whole_market_moved(ctx):
    days = [("2026-12-11", "2026-12-14", -1)]  # a Monday: the weekend's news counts
    assert ctx.market_days(days) == {}
    headline(ctx, "Sensex crashes over 900 points", hours=17)                                                # no reason given
    headline(ctx, "Sensex, Nifty may fall further as FIIs sell", hours=17.1)                                 # a forecast
    headline(ctx, "Nifty Bank falls 2% after RBI circular", hours=17.2)                                      # a sector
    headline(ctx, "Sensex rises 300 points as crude cools", hours=17.3)                                      # the other way
    assert ctx.market_days(days) == {}
    headline(ctx, "Sensex slips 200 points in early trade on weak global cues", hours=22.5)                  # 10:10
    assert ctx.market_days(days)["2026-12-14"]["title"].startswith("Sensex slips 200")
    headline(ctx, "Sensex tanks 900 points as US Fed signals fewer cuts than expected", hours=16.5)          # 16:10
    headline(ctx, "Closing bell: Nifty falls below 25,300 amid global sell-off", hours=14)
    got = ctx.market_days(days)["2026-12-14"]
    assert got["title"].startswith("Sensex tanks 900") and got["kind"] == "market"                           # the first report once the day was over
    # which shares fell is not why they fell, and a level "nearing" is no cause at all
    for h, t in ((16.6, "Sensex plunges 923 points, Nifty drops 234 points as IT, bank stocks drag markets"), (16.6, "Sensex slides over 700 points as Nifty nears 25,300")):
        headline(ctx, t, hours=h)
    assert ctx.market_days(days)["2026-12-14"]["title"].startswith("Sensex tanks 900")
    up = [("2026-12-11", "2026-12-14", 1)]
    headline(ctx, "Markets rebound sharply on falling crude, Sensex jumps 752 points by closing", hours=16.6)  # crude falls, the market doesn't
    assert ctx.market_days(up)["2026-12-14"]["title"].startswith("Markets rebound")
    headline(ctx, "GIFT Nifty falls over 150 pts, signals weak start for Sensex, Nifty; crude oil surges - Moneycontrol.com", hours=20, source="Google News: search")  # before the open
    headline(ctx, "Sensex loses 170 points, Nifty slips amid mixed global cues", hours=16.4)                 # says nothing
    assert ctx.market_days(days)["2026-12-14"]["title"].startswith("Sensex tanks 900")
    headline(ctx, "Sensex sinks 600 points after Fed rate hike", hours=25)                                   # 13 December, 07:40: about an earlier day
    assert "sinks 600" not in ctx.market_days(days)["2026-12-14"]["title"]


def test_a_market_report_of_the_evening_before_does_not_explain_a_day(ctx):
    big = {"HDFCBANK": [("2026-12-11", "2026-12-14", -1)]}
    headline(ctx, "Sensex slumps 600 points; bank stocks tumble 3%", hours=3 * 24 + 14)                       # 11 December, 18:40
    headline(ctx, "HDFC Bank Share Price Highlights: HDFC Bank Stock Price History", hours=18, symbols=["HDFCBANK"])
    assert ctx.on_big_days(big, SECTORS) == {}
    headline(ctx, "Sensex drops 400 points; bank stocks slump 2%", hours=16)
    headline(ctx, "Bank stocks fall 2% after RBI tightens provisioning", hours=20)
    headline(ctx, "Bank stocks sink 2%", hours=17)
    got = [e["title"] for e in ctx.on_big_days(big, SECTORS)["HDFCBANK"]["2026-12-14"]]
    assert got == ["Bank stocks fall 2% after RBI tightens provisioning", "Bank stocks sink 2%"]              # the cause first; the market report gives way


@pytest.mark.parametrize("title,way", [
    ("Maharashtra farm relief package, pension liabilities hit PSU bank stocks", -1),   # 16 December: the reason, but neither "fall" nor "after"
    ("Cyber fears, credit worries drag PSB shares lower; PSU Bank index falls", -1),    # 21 December
    ("RBI hike lifts banks", 1),
    ("Sensex rises 0.52% as RBI hike lifts banks, Nifty gains", 1),
    ("Sensex rises as pharma lifts index; banks fall 2%, shares sink", 0),              # both ways
    ("SBI hits record high", 0),
])
def test_which_way_a_headline_says_prices_went(title, way):
    assert moved(title) == way


def test_a_day_s_reason_may_come_first_in_the_headline(ctx):
    big = {"SBIN": [("2026-12-11", "2026-12-14", -1)]}
    headline(ctx, "Nifty PSU Bank index slides 3%; BOI, UBI, BOB down up to 5%", hours=21)
    headline(ctx, "Farm relief package, pension liabilities hit PSU bank stocks", hours=15)
    headline(ctx, "Anjali Labtech IPO opens today: Why brokerages recommend subscribing", hours=23, symbols=["SBIN"])
    headline(ctx, "8th Pay Commission: check SBI's fitment factor estimate", hours=22, symbols=["SBIN"])
    got = [e["title"] for e in ctx.on_big_days(big, SECTORS)["SBIN"]["2026-12-14"]]
    assert got == ["Farm relief package, pension liabilities hit PSU bank stocks", "Nifty PSU Bank index slides 3%; BOI, UBI, BOB down up to 5%"]


def test_a_filing_after_the_close_moves_the_next_session(ctx):
    """An order NSE received at 19:37 can't have moved that day's price."""
    filing = lambda at: {"time": at, "subject": "Action(s) taken or orders passed", "text": "", "link": None}
    ctx.store.put("filings:IN", {"looked": None, "items": {"SBIN": [filing("2026-12-11T19:37:00+05:30"), filing("2026-12-11T14:00:00+05:30")]}})
    days = ctx.on_big_days({"SBIN": [("2026-12-10", "2026-12-11", -1), ("2026-12-11", "2026-12-14", -1)]}, SECTORS)["SBIN"]
    assert [e["when"][11:16] for e in days["2026-12-11"]] == ["14:00"] and [e["when"][11:16] for e in days["2026-12-14"]] == ["19:37"]
