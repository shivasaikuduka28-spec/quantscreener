"""Headlines reach the companies they are about, and only those. The headlines are real ones of December 2026 or modelled on them."""
from types import SimpleNamespace

import pytest

from quantscreener.config import Settings
from quantscreener.data.base import NSE
from quantscreener.news.engine import RETIED, NewsEngine, match_symbols
from quantscreener.news.names import SHORT, headline, names_for


@pytest.mark.parametrize("title,about", [
    # sister companies and namesakes used to count as the company itself
    ("SBI Life shares jump 5% after Q3 results", {"SBILIFE"}),
    ("SBI Card stock falls 6% as bad loans rise", {"SBICARD"}),
    ("SBI Securities: Anjali Labtech IPO opens today", set()),
    ("State Bank of Pakistan cuts rates", set()),
    ("Reliance Power hits lower circuit after ED raid", set()),
    ("India's reliance on Russian oil falls", set()),
    ("Reliance Industries, Reliance Jio plan new tariffs", {"RELIANCE"}),
    ("Brokerage upgrades Tech Mahindra with higher target price", {"TECHM"}),
    ("RBI Approves Kotak Mahindra Proposal To Acquire 9.99% Stake In IndusInd Bank", {"KOTAKBANK", "INDUSINDBK"}),
    ("AI vs IT Services: Anand Mahindra Says India\u2019s Biggest Opportunity Is Yet To Come", set()),
    ("Mahindra & Mahindra shares gain; Mahindra Finance slips", {"M&M", "M&MFIN"}),
    ("Adani Power shares crash", {"ADANIPOWER"}),
    ("Tata Motors PV shares fall 5%", {"TMPV"}),
    ("Tata Motors shares rise", {"TMPV", "TMCV"}),
    ("ITC Hotels shares fall", {"ITCHOTELS"}),
    ("GST Council clarifies ITC claims for exporters", set()),
    ("TDS, TCS rules change from January", set()),
    ("Reserve Bank of India keeps repo rate", set()),
    # what headlines call a company, not its registered name
    ("Last dividend shares of 2026: RVNL vs IRCON - Which railway PSU stock to buy", {"RVNL"}),
    ("CDSL, NSDL expand consolidated account statements to show bank deposits", {"CDSL", "NSDL"}),
    ("Nifty PSU Bank index slide 3%; BOI, UBI, BOB, Central Bank down up to 5%", {"BANKINDIA", "UNIONBANK", "BANKBARODA"}),
    ("HAL shares rally 5%, Zen Tech, BDL in focus", {"HAL", "BDL"}),
    ("Polycab shares slump 6%", {"POLYCAB"}),
    ("Dr. Reddy\u2019s, Cipla drag most", {"DRREDDY", "CIPLA"}),
    # an exchange or an everyday word is no company
    ("BSE Sensex Falls 446 Points", set()),
    ("BSE shares fall 5% as Sebi mulls weekly expiry ban", {"BSE"}),
    ("Gold prices: where are MCX gold, silver rates headed", set()),
    ("A new idea for the oil market", set()),
    # a house's opinion is news about the others
    ("Kotak Institutional Equities downgrades Asian Paints", {"ASIANPAINT"}),
    ("Kotak downgrades Asian Paints to sell", {"ASIANPAINT"}),
    ("Jefferies downgrades Kotak Bank", {"KOTAKBANK"}),
    ("Nifty may hit 28,000 by March: Kotak", set()),
    ("SBI sees GDP growth at 6.5%", set()),
    ("SBI expects credit growth of 14%", {"SBIN"}),
    ("HDFC Bank cuts deposit rates by 25 bps", {"HDFCBANK"}),
    ("Private banks may outperform PSBs, says Motilal Oswal; ICICI Bank, HDFC Bank, Kotak among top picks", {"ICICIBANK", "HDFCBANK", "KOTAKBANK"}),
])
def test_whom_an_indian_headline_is_about(title, about):
    assert set(match_symbols(title, "IN")) == about


@pytest.mark.parametrize("title,about", [
    ("Morgan Stanley downgrades Tesla to underweight", {"TSLA"}),
    ("Citi raises Celsius price target to $48, sees brand recovery", set()),
    ("Goldman Sachs profit jumps 20% on trading", {"GS"}),
    ("Accenture gets price target lift at Citi on hopes of continued momentum", {"ACN"}),
    ("Micron upgraded to buy at Goldman Sachs as memory prices climb", {"MU"}),
    ("Citi target raised at Goldman Sachs", {"C"}),
    ("Citi shares fall 4% after results", {"C"}),
    ("S&P 500 to hit 8,000, says JPMorgan", set()),
    ("US intel says Iran moved missiles", set()),
    ("Intel shares surge on chip deal", {"INTC"}),
    ("Governor Abbott signs bill", set()),
])
def test_whom_an_american_headline_is_about(title, about):
    assert set(match_symbols(title, "US")) == about


def test_a_company_nobody_follows_is_not_mistaken_for_one():
    """With only the bank followed, SBI Life's headline is nobody's, not the bank's."""
    only = {"SBIN": SHORT["IN"]["SBIN"]}
    assert match_symbols("SBI Life shares jump 5%", "IN", only) == [] and match_symbols("SBI shares jump 5%", "IN", only) == ["SBIN"]


def test_who_wrote_it_is_not_what_it_is_about():
    t = "Nifty PSU Bank Falls Over 3% as Bank of Maharashtra, SBI and Others Decline - Angel One"
    assert set(match_symbols(headline(t, "Google News: Nifty/Sensex"), "IN")) == {"MAHABANK", "SBIN"}
    assert headline("Stock in focus - Reliance Industries", "LiveMint Markets").endswith("Reliance Industries")
    assert names_for("IN").blank("Bank of Baroda, Tata Power stocks up") == "·, · stocks up"


def test_stored_headlines_are_matched_again():
    m = SimpleNamespace(id="IN", cal=NSE, universe={"SBIN": "Financial Services", "M&M": "Automobile", "SUNPHARMA": "Healthcare"}, names={}, name="India", currency="INR")
    n = NewsEngine(Settings(_env_file=None), None, None, m)
    row = lambda title, symbols, by="lexicon", at="2026-12-11T10:00:00+05:30": {"title": title, "symbols": symbols, "scored_by": by, "published": at, "source": "LiveMint Markets"}
    assert n.retie(row("SBI Life shares jump 5%", ["SBIN"])) == []
    assert n.retie(row("Anjali Labtech IPO opens today", ["SBIN"])) == []                              # only the summary named SBI Securities
    assert n.retie(row("Pharma tariffs loom", ["SUNPHARMA"], by="grok")) == ["SUNPHARMA"]              # an AI knew whom it concerns
    assert n.retie(row("Tech Mahindra slips", ["M&M"], by="grok")) == []                               # but it kept what the old rule added
    assert n.retie(row("A PSU bank fell 5%", ["SBIN"], at=RETIED + "T10:00:00+05:30")) == ["SBIN"]     # stored by the new rule
    assert n.tie("Why this PSU bank fell 5% today", "Shares of State Bank of India fell after its results.", "LiveMint Markets") == ["SBIN"]
    assert n.tie("Why this stock fell 5% today", "Why this stock fell 5% today  SBI", "Google News: x") == []
