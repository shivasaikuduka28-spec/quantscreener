"""Real-time market news, one engine per market: free RSS feeds from Indian or
US financial media and Google News, de-duplicated, mapped to stocks and scored
for sentiment and impact.

Scoring has two tiers:
1. A finance-tuned lexicon with negation handling (always on, no key needed).
2. Grok, when XAI_API_KEY is set: batches of new headlines are scored for
   sentiment, market impact and affected symbols, and Grok writes a short
   market brief using live web + X search.
"""
from __future__ import annotations

import hashlib
import html
import logging
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

import numpy as np

from ..data.base import IST, NSE, now_ist
from ..universe import NIFTY50

log = logging.getLogger(__name__)

BRIEF_LEAD = timedelta(minutes=75)  # a session's market brief is written from this long before the open
BRIEF_SHOWN = timedelta(hours=18)   # and shown until it is yesterday's news

FEEDS_IN = {
    "Google News: Nifty/Sensex": "https://news.google.com/rss/search?q=Nifty+OR+Sensex+OR+%22stock+market%22+India+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "Google News: RBI/economy": "https://news.google.com/rss/search?q=RBI+OR+inflation+OR+GDP+India+economy+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
    "Economic Times Markets": "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "Economic Times Stocks": "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
    "Moneycontrol Markets": "https://www.moneycontrol.com/rss/marketreports.xml",
    "Moneycontrol Business": "https://www.moneycontrol.com/rss/business.xml",
    "LiveMint Markets": "https://www.livemint.com/rss/markets",
    "Business Standard Markets": "https://www.business-standard.com/rss/markets-106.rss",
    "NDTV Profit": "https://feeds.feedburner.com/ndtvprofit-latest",
}
FEEDS = FEEDS_IN  # backwards-compatible name
FEEDS_US = {
    "Google News: US stocks": "https://news.google.com/rss/search?q=%22stock+market%22+OR+%22S%26P+500%22+OR+Nasdaq+OR+%22Dow+Jones%22+when:1d&hl=en-US&gl=US&ceid=US:en",
    "Google News: Fed/economy": "https://news.google.com/rss/search?q=%22Federal+Reserve%22+OR+inflation+OR+%22jobs+report%22+OR+Treasury+yields+when:1d&hl=en-US&gl=US&ceid=US:en",
    "CNBC Markets": "https://www.cnbc.com/id/10000664/device/rss/rss.html",
    "CNBC Top News": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "MarketWatch Top Stories": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "MarketWatch Real-time": "https://feeds.content.dowjones.io/public/rss/mw_realtimeheadlines",
    "WSJ Markets": "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain",
    "Yahoo Finance": "https://finance.yahoo.com/news/rssindex",
    "Seeking Alpha Market Currents": "https://seekingalpha.com/market_currents.xml",
    "Investing.com Stock Market": "https://www.investing.com/rss/news_25.rss",
}

POS = {
    "surge": 2, "surges": 2, "soar": 2, "soars": 2, "rally": 2, "rallies": 2, "jump": 1.5, "jumps": 1.5,
    "gain": 1, "gains": 1, "rise": 1, "rises": 1, "up": 0.5, "record high": 2, "all-time high": 2,
    "beat": 1.5, "beats": 1.5, "upgrade": 2, "upgrades": 2, "outperform": 1.5, "buy": 1, "bullish": 2,
    "strong": 1, "robust": 1.5, "growth": 1, "profit rises": 2, "profit jumps": 2, "order win": 2,
    "wins order": 2, "bags order": 2, "approval": 1, "rate cut": 2, "cuts rate": 2, "inflows": 1.5,
    "buyback": 1.5, "dividend": 1, "recovery": 1, "rebound": 1.5, "expands": 1, "positive": 1,
    "optimism": 1.5, "upbeat": 1.5, "boost": 1.5, "eases": 1, "cooling inflation": 2, "deal": 0.5,
}
NEG = {
    "crash": -2.5, "crashes": -2.5, "plunge": -2, "plunges": -2, "tumble": -2, "tumbles": -2, "slump": -2,
    "fall": -1, "falls": -1, "drop": -1, "drops": -1, "decline": -1, "declines": -1, "down": -0.5,
    "miss": -1.5, "misses": -1.5, "downgrade": -2, "downgrades": -2, "sell": -1, "bearish": -2,
    "weak": -1, "loss": -1.5, "losses": -1.5, "profit falls": -2, "fraud": -3, "probe": -1.5, "raid": -2,
    "penalty": -1.5, "ban": -1.5, "rate hike": -2, "hikes rate": -2, "outflows": -1.5, "selloff": -2,
    "sell-off": -2, "war": -2, "tariff": -1.5, "tariffs": -1.5, "sanctions": -1.5, "recession": -2.5,
    "default": -2.5, "inflation rises": -1.5, "volatile": -0.5, "fears": -1.5, "concern": -1, "concerns": -1,
    "slowdown": -1.5, "resigns": -1.5, "pledge": -1, "downturn": -1.5, "warning": -1, "lower": -0.5,
}
POS.update({"climbs": 1, "advances": 1, "rallied": 2, "higher": 0.5, "strengthens": 1, "edges higher": 0.5,
            "outperforms": 1.5, "accumulate": 1, "overweight": 1.5, "margin expansion": 1.5})
NEG.update({"slips": -1, "slip": -1, "dips": -1, "dip": -1, "sheds": -1, "retreats": -1, "weakens": -1,
            "edges lower": -0.5, "underperform": -1.5, "underweight": -1.5, "reduce": -1, "margin pressure": -1.5,
            "slashes": -1.5, "cuts guidance": -2, "layoffs": -1, "tensions": -1, "tension": -1})
NEGATORS = {"not", "no", "never", "fails", "without", "despite", "halts"}

# Phrases that allow words in between, and market-specific macro logic a plain
# lexicon gets backwards: India imports most of its oil, so falling crude and a
# stronger rupee help Indian equities; in the US crude cuts both ways (energy
# profits vs inflation), so those headlines are neutralised instead.
_UP = r"(?:rises?|rose|jumps?|surges?|soars?|climbs?|gains?|spikes?|higher|up|firms?|hardens?)"
_DOWN = r"(?:falls?|fell|drops?|slips?|slides?|declines?|eases?|dips?|plunges?|tumbles?|lower|down|softens?|cools?)"
PATTERNS_COMMON: list[tuple[str, float]] = [
    (r"\b(?:bags?|wins?|secures?|receives?|bagged|won)\b.{0,40}\b(?:orders?|contracts?|deals?)\b", 2.0),
    (r"\b(?:profit|earnings|revenue|sales|ebitda|eps)\b.{0,25}\b" + _UP, 2.0),
    (r"\b(?:profit|earnings|revenue|sales|ebitda|eps)\b.{0,25}\b" + _DOWN, -2.0),
    (r"\b(?:us |treasury |bond )?yields?\b.{0,15}\b" + _UP, -2.5),
    (r"\b(?:us |treasury |bond )?yields?\b.{0,15}\b" + _DOWN, 2.5),
    (r"\b(?:inflation|cpi|wpi)\b.{0,25}\b" + _DOWN, 3.0),
    (r"\b(?:inflation|cpi|wpi)\b.{0,25}\b" + _UP, -3.0),
    (r"\b(?:india )?vix\b.{0,20}\b" + _UP, -4.0),  # outweighs the generic "surges"
    (r"\b(?:repo rate|rates?)\b.{0,20}\b(?:cut|cuts|lowered|reduced)\b", 2.0),
    (r"\b(?:rbi|fed|fomc|federal reserve|powell)\b.{0,30}\b(?:cuts?|lowers?)\b.{0,15}\brates?\b", 2.0),
    (r"\b(?:rbi|fed|fomc|federal reserve|powell)\b.{0,30}\b(?:hikes?|raises?)\b.{0,15}\brates?\b", -2.0),
    (r"\bupgrades?\b.{0,40}\b(?:target|rating)\b", 1.0),
    (r"\bdowngrades?\b.{0,40}\b(?:target|rating)\b", -1.0),
    (r"\b(?:raises?|lifts?|boosts?|hikes?)\b.{0,25}\b(?:guidance|outlook|forecast)\b", 2.0),
    (r"\b(?:cuts?|lowers?|slashes?|trims?)\b.{0,25}\b(?:guidance|outlook|forecast)\b", -2.0),
]
PATTERNS_IN: list[tuple[str, float]] = [
    (r"\b(?:crude|brent|oil prices?)\b.{0,25}\b" + _DOWN, 3.0),
    (r"\b(?:crude|brent|oil prices?)\b.{0,25}\b" + _UP, -3.0),
    (r"\brupee\b.{0,25}\b(?:strengthens|gains?|rises?|surges?|appreciates?|firms?)", 1.0),
    (r"\brupee\b.{0,25}\b(?:weakens|falls?|slips?|depreciates?|record low|hits? low)", -1.5),
    (r"\b(?:fiis?|fpis?|foreign investors?)\b.{0,25}\b(?:buy|bought|net buyers?|pump|inflows?)", 1.5),
    (r"\b(?:fiis?|fpis?|foreign investors?)\b.{0,25}\b(?:sell|sold|net sellers?|pull out|dump|outflows?)", -1.5),
]
PATTERNS_US: list[tuple[str, float]] = [
    # cancel the generic verb: an oil move is not a clear signal for the S&P 500
    (r"\b(?:crude|wti|brent|oil prices?)\b.{0,25}\b" + _DOWN, 1.0),
    (r"\b(?:crude|wti|brent|oil prices?)\b.{0,25}\b" + _UP, -1.5),
    (r"\b(?:government )?shutdown\b", -1.5),
    (r"\b(?:antitrust|doj|ftc)\b.{0,30}\b(?:sues?|lawsuit|probe|investigat\w*)", -2.0),
    (r"\b(?:etf|fund)s?\b.{0,20}\b(?:inflows?)\b", 1.0),
]
PATTERNS = PATTERNS_COMMON + PATTERNS_IN  # India set; kept for backwards compatibility
MARKET_PATTERNS = {"IN": PATTERNS_COMMON + PATTERNS_IN, "US": PATTERNS_COMMON + PATTERNS_US}
HIGH_IMPACT_IN = {
    "rbi": 1.0, "repo": 1.0, "fed": 0.9, "fomc": 0.9, "budget": 1.0, "gdp": 0.8, "inflation": 0.8, "cpi": 0.8,
    "war": 1.0, "election": 0.9, "fii": 0.7, "fpi": 0.7, "crude": 0.6, "tariff": 0.8, "sebi": 0.7,
    "results": 0.6, "earnings": 0.6, "q1": 0.5, "q2": 0.5, "q3": 0.5, "q4": 0.5, "nifty": 0.5,
    "sensex": 0.5, "rupee": 0.5, "monsoon": 0.4, "us market": 0.6, "wall street": 0.6, "china": 0.5,
}
HIGH_IMPACT = HIGH_IMPACT_IN
HIGH_IMPACT_US = {
    "fed": 1.0, "fomc": 1.0, "federal reserve": 1.0, "powell": 0.9, "cpi": 0.9, "inflation": 0.8, "pce": 0.8,
    "jobs report": 0.9, "payrolls": 0.9, "nonfarm": 0.9, "unemployment": 0.6, "gdp": 0.8, "recession": 0.9,
    "treasury": 0.6, "yields": 0.6, "tariff": 0.9, "tariffs": 0.9, "war": 1.0, "election": 0.8, "shutdown": 0.8,
    "debt ceiling": 0.9, "earnings": 0.6, "guidance": 0.7, "results": 0.5, "s&p 500": 0.5, "nasdaq": 0.5,
    "dow": 0.4, "wall street": 0.5, "sec": 0.5, "antitrust": 0.6, "opec": 0.5, "china": 0.5, "ai": 0.4,
    "vix": 0.6, "oil": 0.4,
}
MARKET_IMPACT = {"IN": HIGH_IMPACT_IN, "US": HIGH_IMPACT_US}

ALIASES_IN = {
    "RELIANCE": ["reliance industries", "ril", "reliance"], "TCS": ["tcs", "tata consultancy"],
    "HDFCBANK": ["hdfc bank"], "ICICIBANK": ["icici bank"], "INFY": ["infosys"], "SBIN": ["sbi", "state bank"],
    "BHARTIARTL": ["airtel", "bharti"], "ITC": ["itc"], "LT": ["larsen", "l&t"], "KOTAKBANK": ["kotak"],
    "AXISBANK": ["axis bank"], "HINDUNILVR": ["hul", "hindustan unilever"], "BAJFINANCE": ["bajaj finance"],
    "BAJAJFINSV": ["bajaj finserv"], "MARUTI": ["maruti"], "M&M": ["mahindra", "m&m"], "SUNPHARMA": ["sun pharma"],
    "TITAN": ["titan"], "ASIANPAINT": ["asian paints"], "WIPRO": ["wipro"], "HCLTECH": ["hcl tech", "hcltech"],
    "TECHM": ["tech mahindra"], "ULTRACEMCO": ["ultratech"], "NTPC": ["ntpc"], "POWERGRID": ["power grid"],
    "ONGC": ["ongc"], "COALINDIA": ["coal india"], "ADANIENT": ["adani enterprises", "adani"],
    "ADANIPORTS": ["adani ports"], "TATASTEEL": ["tata steel"], "TMPV": ["tata motors"], "JSWSTEEL": ["jsw steel"],
    "HINDALCO": ["hindalco"], "GRASIM": ["grasim"], "NESTLEIND": ["nestle"], "CIPLA": ["cipla"],
    "DRREDDY": ["dr reddy"], "APOLLOHOSP": ["apollo hospitals"], "EICHERMOT": ["eicher", "royal enfield"],
    "BAJAJ-AUTO": ["bajaj auto"], "HDFCLIFE": ["hdfc life"], "SBILIFE": ["sbi life"], "BEL": ["bharat electronics"],
    "TRENT": ["trent", "zudio"], "ETERNAL": ["eternal", "zomato", "blinkit"], "JIOFIN": ["jio financial"],
    "SHRIRAMFIN": ["shriram finance"], "INDIGO": ["indigo", "interglobe"], "TATACONSUM": ["tata consumer"],
    "MAXHEALTH": ["max healthcare"],
}
ALIASES = ALIASES_IN
# Company names as they appear in US headlines. Ambiguous words (Target, Visa
# the travel document, "ups") are avoided; tickers are matched separately.
ALIASES_US = {
    "AAPL": ["apple", "iphone"], "MSFT": ["microsoft"], "NVDA": ["nvidia"], "AVGO": ["broadcom"],
    "ORCL": ["oracle"], "CRM": ["salesforce"], "ADBE": ["adobe"], "AMD": ["amd", "advanced micro devices"],
    "CSCO": ["cisco"], "ACN": ["accenture"], "IBM": ["ibm"], "QCOM": ["qualcomm"], "TXN": ["texas instruments"],
    "INTU": ["intuit"], "NOW": ["servicenow"], "AMAT": ["applied materials"], "MU": ["micron"], "INTC": ["intel"],
    "GOOGL": ["alphabet", "google", "youtube", "waymo"], "META": ["meta platforms", "meta", "facebook", "instagram",
                                                                   "whatsapp"],
    "NFLX": ["netflix"], "DIS": ["disney"], "CMCSA": ["comcast"], "T": ["at&t"], "VZ": ["verizon"],
    "TMUS": ["t-mobile"], "AMZN": ["amazon", "aws"], "TSLA": ["tesla"], "HD": ["home depot"],
    "MCD": ["mcdonald's", "mcdonalds"], "NKE": ["nike"], "SBUX": ["starbucks"], "LOW": ["lowe's", "lowes"],
    "BKNG": ["booking holdings"], "TJX": ["tjx"], "WMT": ["walmart"], "PG": ["procter & gamble", "p&g"],
    "KO": ["coca-cola"], "PEP": ["pepsico", "pepsi"], "COST": ["costco"], "PM": ["philip morris"],
    "MO": ["altria"], "MDLZ": ["mondelez"], "BRK-B": ["berkshire"], "JPM": ["jpmorgan", "jp morgan"],
    "V": ["visa inc"], "MA": ["mastercard"], "BAC": ["bank of america"], "WFC": ["wells fargo"],
    "GS": ["goldman sachs", "goldman"], "MS": ["morgan stanley"], "AXP": ["american express", "amex"],
    "BLK": ["blackrock"], "C": ["citigroup", "citi"], "SCHW": ["charles schwab", "schwab"],
    "SPGI": ["s&p global"], "LLY": ["eli lilly", "lilly"], "UNH": ["unitedhealth"],
    "JNJ": ["johnson & johnson", "j&j"], "ABBV": ["abbvie"], "MRK": ["merck"], "PFE": ["pfizer"],
    "TMO": ["thermo fisher"], "ABT": ["abbott"], "DHR": ["danaher"], "AMGN": ["amgen"],
    "ISRG": ["intuitive surgical"], "GILD": ["gilead"], "CAT": ["caterpillar"],
    "GE": ["general electric", "ge aerospace"], "HON": ["honeywell"], "UNP": ["union pacific"],
    "UPS": ["united parcel"], "RTX": ["rtx", "raytheon"], "BA": ["boeing"], "DE": ["deere"],
    "LMT": ["lockheed"], "XOM": ["exxon"], "CVX": ["chevron"], "COP": ["conocophillips"],
    "NEE": ["nextera"], "DUK": ["duke energy"], "SO": ["southern company"], "PLD": ["prologis"],
    "AMT": ["american tower"], "LIN": ["linde"],
}
MARKET_ALIASES = {"IN": ALIASES_IN, "US": ALIASES_US}
# Upper-case tickers that are also everyday words: only matched as $TICK or EXCH:TICK.
# A headline is kept only if it names a stock in the universe or one of these
# market terms: the general business feeds also carry film, lifestyle and
# gadget stories, which would clutter the list and dilute the sentiment.
_MARKET_TERMS = (
    r"stocks?|shares?|equit(?:y|ies)|markets?|index|indices|investors?|traders?|trading|earnings|results|profits?|"
    r"revenue|sales|quarter(?:ly)?|q[1-4]|guidance|outlook|forecast|dividends?|buyback|ipos?|listing|merger|acquisitions?|"
    r"acquires?|takeover|stake|valuation|downgrades?|upgrades?|target price|brokerages?|analysts?|bonds?|yields?|"
    r"treasur(?:y|ies)|interest rates?|rate (?:cut|hike)s?|inflation|cpi|ppi|pce|gdp|pmi|jobs|payrolls?|unemployment|"
    r"central bank|currenc(?:y|ies)|dollar|crude|oil|opec|gold|commodit(?:y|ies)|tariffs?|trade (?:war|deal)|sanctions|"
    r"econom(?:y|ic|ies)|fiscal|budget|recession|funds?|etfs?|futures|options|derivatives|volatility|vix|bull(?:ish)?|"
    r"bear(?:ish)?|rall(?:y|ies)|sell-?off|crash|correction|sectors?|banks?|banking|lenders?|insurers?|pharma|auto(?:maker)?s?|"
    r"metals?|steel|cement|realty|fmcg|energy|power|telecom|semiconductors?|chips?|chipmakers?|capex|orders?|contracts?|"
    r"debt|loans?|credit|default|bankruptcy|layoffs?|regulator|antitrust|ceo|cfo|board|company|companies|firms?|"
    r"wall street|war|election|geopolitic\w*|china|exports?|imports?|monsoon|ai"
)
MARKET_TERMS = {
    "IN": re.compile(rf"\b(?:{_MARKET_TERMS}|nifty|sensex|bse|nse|sebi|rbi|repo|rupee|dalal street|fii|fpi|dii|"
                     rf"mutual funds?|sip|f&o|psu|nbfc|gst)\b", re.I),
    "US": re.compile(rf"\b(?:{_MARKET_TERMS}|s&p|nasdaq|dow|russell|fed|federal reserve|powell|fomc|sec|nyse|"
                     rf"magnificent seven|mega-?caps?|small-?caps?|shutdown|debt ceiling)\b", re.I),
}


def is_relevant(text: str, symbols: list[str], market: str = "IN") -> bool:
    """Does a headline bear on this market (a universe stock or a market term)?"""
    return bool(symbols) or bool(MARKET_TERMS.get(market, MARKET_TERMS["IN"]).search(text))


_TICKER_WORDS = {"NOW", "LOW", "CAT", "COST", "ALL", "ON", "IT", "AI", "SO", "DE", "GE", "HD", "MA", "MS", "GS",
                 "PG", "PM", "MO", "KO", "BA", "C", "T", "V", "DIS", "LIN", "AMT", "UPS", "HON", "NEE", "MU", "CL"}


def lexicon_sentiment(text: str, market: str = "IN") -> float:
    t = text.lower()
    words = re.findall(r"[a-z&\-]+", t)
    score, hits = 0.0, 0
    for phrase, w in list(POS.items()) + list(NEG.items()):
        if " " in phrase or "-" in phrase:
            if phrase in t:
                score += w
                hits += 1
    for i, wd in enumerate(words):
        w = POS.get(wd) or NEG.get(wd)
        if w is None:
            continue
        if any(x in NEGATORS for x in words[max(0, i - 3):i]):
            w = -0.7 * w
        score += w
        hits += 1
    for pat, w in MARKET_PATTERNS.get(market, PATTERNS):
        if re.search(pat, t):
            score += w
            hits += 1
    if not hits:
        return 0.0
    return float(math.tanh(score / 3))


def impact_weight(text: str, market: str = "IN") -> float:
    t = text.lower()
    table = MARKET_IMPACT.get(market, HIGH_IMPACT)
    return float(min(1.0, 0.3 + max([w for k, w in table.items() if re.search(rf"\b{re.escape(k)}\b", t)], default=0.0)))


_SUFFIXES = re.compile(r"(?:\b(?:limited|ltd\.?|co\.?|company|corporation|corp\.?|inc\.?)|\(india\))\s*$")


def name_aliases(names: dict[str, str], known: dict[str, list[str]]) -> dict[str, list[str]]:
    """Headline aliases from company names for symbols without hand-written
    ones: "Federal Bank Ltd." -> "federal bank". Short single words are skipped
    (too many false matches)."""
    out = {}
    for sym, name in (names or {}).items():
        if sym in known or not name or name == sym:
            continue
        n = name.lower().strip()
        for _ in range(4):
            n = _SUFFIXES.sub("", n).strip(" .,&")
        n = re.sub(r"^the\s+", "", n)
        if len(n.split()) >= 2 or len(n) >= 7:
            out[sym] = [n]
    return out


def match_symbols(text: str, market: str = "IN", aliases: dict | None = None) -> list[str]:
    t = " " + text.lower() + " "
    aliases = aliases or MARKET_ALIASES.get(market, ALIASES)
    out = []
    for sym, names in aliases.items():
        # whole words only, and not inside hyphenated words ("meta-analysis", "start-ups")
        if any(re.search(rf"(?<![a-z])(?<![a-z]-){re.escape(n)}(?![a-z])(?!-[a-z])", t) for n in names):
            out.append(sym)
    if market == "US":
        # $NVDA, (NASDAQ: NVDA), NYSE:KO, or a bare upper-case ticker that is not a common word
        for m in re.finditer(r"(?:\$|\b(?:NYSE|NASDAQ|Nasdaq)\s*:\s*)([A-Z]{1,5}(?:[.-][A-Z])?)\b", text):
            sym = m.group(1).replace(".", "-")
            if sym in aliases and sym not in out:
                out.append(sym)
        for m in re.finditer(r"(?<![A-Za-z$])([A-Z]{3,5})(?![A-Za-z])", text):
            sym = m.group(1)
            if sym in aliases and sym not in _TICKER_WORDS and sym not in out:
                out.append(sym)
    return out


class NewsEngine:
    def __init__(self, settings, llm, store, market=None, synthetic: bool = False):
        self.s = settings
        self.llm = llm
        self.store = store
        self.market = market
        self.mid = market.id if market is not None else "IN"
        self.feeds = FEEDS_US if self.mid == "US" else FEEDS_IN
        self.universe = set(market.universe) if market is not None else set(NIFTY50)
        base = MARKET_ALIASES.get(self.mid, ALIASES)
        self.aliases = {**base, **name_aliases(getattr(market, "names", None) or {}, base)}
        self.tz = market.cal.tz if market is not None else IST
        self.synthetic = synthetic
        self.items: dict[str, dict] = {}
        self.brief: dict | None = None
        self._lock = threading.Lock()
        self._hydrated = False

    def _hydrate(self):
        """Reload the last 3 days' scored headlines and the market brief, so a
        restart (every run on GitHub Actions) doesn't pay to score them again."""
        self._hydrated = True
        if self.store is None:
            return
        try:
            since = (self._now() - timedelta(days=3)).isoformat()
            for r in self.store.recent_news(self.mid, since):
                ts = datetime.fromisoformat(r["published"])
                self.items[r["id"]] = {"id": r["id"], "title": r["title"], "summary": "", "link": r.get("link"),
                                       "source": r.get("source"), "published": ts.astimezone(self.tz),
                                       "market": self.mid, "sentiment": r.get("sentiment") or 0.0,
                                       "impact": r.get("impact") or 0.0, "symbols": r.get("symbols") or [],
                                       "scored_by": r.get("scored_by") or "lexicon"}
            b = self.store.get(f"news_brief:{self.mid}") or {}
            # until 25 December 2026 a refused call stamped the old text with the new time: those dates are wrong
            self.brief = b if b.get("for") else {"tried": b["tried"]} if b.get("tried") else None
        except Exception as e:
            log.info("news reload failed: %s", e)

    def _now(self) -> datetime:
        return now_ist().astimezone(self.tz)

    # ------------------------------------------------------------
    def _fetch_feed(self, name: str, url: str) -> list[dict]:
        try:
            import feedparser
            import httpx

            r = httpx.get(url, timeout=12, follow_redirects=True,
                          headers={"User-Agent": "Mozilla/5.0 (QuantScreener news reader)"})
            feed = feedparser.parse(r.content)
        except Exception as e:
            log.info("feed %s failed: %s", name, e)
            return []
        out = []
        for e in feed.entries[:40]:
            # some feeds escape their titles twice ("&amp;amp;"); the dashboard escapes once itself
            title = html.unescape(html.unescape(re.sub(r"\s+", " ", e.get("title", "")))).strip()
            if not title:
                continue
            try:
                ts = parsedate_to_datetime(e.get("published") or e.get("updated")).astimezone(self.tz)
            except Exception:
                ts = self._now()
            summary = html.unescape(re.sub(r"<[^>]+>", " ", e.get("summary", "")))[:400]
            out.append({"title": title, "summary": summary, "link": e.get("link"), "source": name, "published": ts})
        return out

    def _synthetic_items(self) -> list[dict]:
        rng = np.random.default_rng(int(self._now().strftime("%Y%m%d%H")) + (7 if self.mid == "US" else 0))
        if self.mid == "US":
            templates = [
                "S&P 500 {d} as Treasury yields {m} ahead of Fed decision", "{c} shares {d} after earnings {b} estimates",
                "Analyst {u} {c} with higher price target", "{c} raises full-year guidance on strong demand",
                "Nasdaq {d} as chip stocks {w2}", "{c} wins large Pentagon contract",
                "DOJ antitrust probe into {c} weighs on shares", "Oil prices {d} as OPEC weighs output",
            ]
            aliases = ALIASES_US
        else:
            templates = [
                "Nifty {d} as FIIs {f} ahead of RBI policy", "{c} shares {d} after Q3 results {b} estimates",
                "Brokerage {u} {c} with higher target price", "Crude oil {d} on global demand {w}",
                "Rupee {d} against dollar as US yields {m}", "{c} bags large order worth Rs 2,000 crore",
                "SEBI probe into {c} unit, stock under pressure", "Wall Street rallies overnight; Asian markets open higher",
            ]
            aliases = ALIASES_IN
        syms = list(aliases)
        out = []
        for i in range(12):
            tpl = templates[rng.integers(len(templates))]
            c = aliases.get(syms[rng.integers(len(syms))], ["company"])[0].title()
            title = tpl.format(d=rng.choice(["rises", "falls", "surges", "slips"]), f=rng.choice(["buy", "sell"]),
                               c=c, b=rng.choice(["beat", "miss"]), u=rng.choice(["upgrades", "downgrades"]),
                               w=rng.choice(["optimism", "concerns"]), m=rng.choice(["rise", "ease"]),
                               w2=rng.choice(["rally", "slide"]))
            out.append({"title": title, "summary": "", "link": None, "source": "synthetic",
                        "published": self._now() - timedelta(minutes=int(rng.integers(0, 600)))})
        return out

    # ------------------------------------------------------------
    def refresh(self, extra_queries: list[str] | None = None) -> dict:
        if not self._hydrated:
            self._hydrate()
        if self.synthetic:
            raw = self._synthetic_items()
        else:
            feeds = dict(self.feeds)
            loc = "hl=en-US&gl=US&ceid=US:en" if self.mid == "US" else "hl=en-IN&gl=IN&ceid=IN:en"
            for q in extra_queries or []:
                feeds[f"Google News: {q}"] = f"https://news.google.com/rss/search?q={q.replace(' ', '+')}+when:2d&{loc}"
            with ThreadPoolExecutor(max_workers=8) as ex:
                raw = [x for lst in ex.map(lambda kv: self._fetch_feed(*kv), feeds.items()) for x in lst]
        new = []
        with self._lock:
            for it in raw:
                key = hashlib.sha1(re.sub(r"[^a-z0-9]", "", it["title"].lower())[:80].encode()).hexdigest()[:16]
                if key in self.items:
                    continue
                text = f"{it['title']}. {it['summary']}"
                syms = match_symbols(text, self.mid, self.aliases)
                if not is_relevant(text, syms, self.mid):
                    continue
                it.update({"id": key, "market": self.mid, "sentiment": lexicon_sentiment(text, self.mid),
                           "impact": impact_weight(text, self.mid), "symbols": syms, "scored_by": "lexicon"})
                self.items[key] = it
                new.append(it)
            cutoff = self._now() - timedelta(days=3)
            self.items = {k: v for k, v in self.items.items() if v["published"] >= cutoff}
        if new and self.llm and self.llm.has_grok:
            self._grok_score(new)
        for it in new:
            self.store.save_news(it, self.mid)
        if self.llm and self.llm.has_grok and self._brief_due(self._now()):
            self._grok_brief()
        return self.snapshot()

    def _brief_due(self, now: datetime) -> bool:
        """One brief a session, from 75 minutes before the open until the close.
        An attempt that got no answer is repeated after an hour."""
        b, cal = self.brief or {}, self.market.cal if self.market is not None else NSE
        if b.get("for") == now.date().isoformat() or (b.get("tried") and now - datetime.fromisoformat(b["tried"]) < timedelta(hours=1)):
            return False
        return cal.is_trading_day(now.date()) and datetime.combine(now.date(), cal.open, cal.tz) - BRIEF_LEAD <= now < cal.session_close(now.date())

    def _grok_score(self, items: list[dict]) -> None:
        for i in range(0, len(items), 40):
            batch = items[i:i + 40]
            lines = "\n".join(f"{j}. {it['title']}" for j, it in enumerate(batch))
            us = self.mid == "US"
            with self.llm.task("news scoring", self.mid):
                res = self._score_batch(lines, us)
            if not isinstance(res, dict):
                continue
            self._apply_scores(res, batch)

    def _score_batch(self, lines: str, us: bool):
        return self.llm.json_task(
                f"You are a sell-side {'US' if us else 'Indian'} equity strategist scoring headlines for their likely "
                f"effect on {'US' if us else 'Indian'} stock prices over the next 1-2 sessions. Be calibrated: most "
                "headlines are noise (impact < 0.3).",
                "Score each headline. Return JSON {\"items\": [{\"i\": index, \"sentiment\": -1..1, "
                f"\"impact\": 0..1, \"symbols\": [{'US tickers, e.g. AAPL, BRK-B' if us else 'NSE symbols'} affected], "
                "\"market_wide\": true/false}]}\n\n" + lines,
            )

    def _apply_scores(self, res: dict, batch: list[dict]):
        for row in res.get("items", []):
            try:
                it = batch[int(row["i"])]
                it["sentiment"] = float(np.clip(row.get("sentiment", it["sentiment"]), -1, 1))
                it["impact"] = float(np.clip(row.get("impact", it["impact"]), 0, 1))
                syms = [str(s).upper().replace(".", "-") for s in row.get("symbols", [])]
                syms = [s for s in syms if s in self.universe]
                it["symbols"] = sorted(set(it["symbols"]) | set(syms))
                it["market_wide"] = bool(row.get("market_wide", False))
                it["scored_by"] = "grok"
            except (KeyError, ValueError, IndexError, TypeError):
                continue

    def _grok_brief(self) -> None:
        if self.mid == "US":
            sys_p = "You are a real-time US equity markets desk analyst. Be concise, factual, cite sources inline."
            ask = ("Using live web and X search, summarise in <=8 bullets what is moving the S&P 500 and Nasdaq right "
                   "now: index futures, Treasury yields, the dollar, oil, Fed speakers and the economic calendar, "
                   "mega-cap and earnings news, sector rotation and notable pre-market or after-hours movers. End "
                   "with a one-line bias for the next session (bullish/bearish/neutral) and the key risk.")
        else:
            sys_p = "You are a real-time Indian markets desk analyst. Be concise, factual, cite sources inline."
            ask = ("Using live web and X search, summarise in <=8 bullets what is moving Nifty/Bank Nifty right now: "
                   "global cues (US futures, Asia, crude, dollar, yields), FII/DII flows, RBI/government policy, major "
                   "corporate news, and option-market positioning. End with a one-line bias for the next session "
                   "(bullish/bearish/neutral) and the key risk.")
        with self.llm.task("market brief", self.mid):
            txt = self.llm.grok(sys_p, ask, live_search=True, max_tokens=1500, fast=True)
        now = self._now()
        # the attempt is noted even when it failed, so a restart doesn't retry every run; a brief keeps the time it was written
        self.brief = {"at": now.isoformat(), "for": now.date().isoformat(), "text": txt, "by": "grok", "tried": now.isoformat()} if txt else \
            {**(self.brief or {}), "tried": now.isoformat()}
        if self.store is not None:
            self.store.put(f"news_brief:{self.mid}", self.brief)

    # ------------------------------------------------------------
    def market_sentiment(self, halflife_hours: float = 6.0) -> dict:
        """`tilt` is what may nudge the forecast: only news an AI has read. The word
        lists can't tell "Toyota's sales fall" from news for the Nifty."""
        now = self._now()
        num = den = read = 0.0
        for it in self.items.values():
            age = max((now - it["published"]).total_seconds() / 3600, 0)
            w = it["impact"] * 0.5 ** (age / halflife_hours)
            if it.get("symbols") and not it.get("market_wide"):
                w *= 0.4  # single-stock stories matter less for the index
            num += w * it["sentiment"]
            den += w
            read += w * (it.get("scored_by") == "grok")
        score = num / den if den else 0.0
        conf = 1 - math.exp(-den / 3)
        return {"score": float(score * conf), "raw": float(score), "confidence": float(conf), "n": len(self.items),
                "tilt": float(score * conf) if den and read >= den / 2 else 0.0}

    def symbol_sentiment(self, sym: str) -> dict:
        rel = [it for it in self.items.values() if sym in it.get("symbols", [])]
        if not rel:
            return {"score": 0.0, "tilt": 0.0, "n": 0}
        w = np.array([it["impact"] for it in rel])
        s = np.array([it["sentiment"] for it in rel])
        read = np.array([it.get("scored_by") == "grok" for it in rel])
        score = float((w * s).sum() / w.sum())
        return {"score": score, "tilt": score if w[read].sum() >= w.sum() / 2 else 0.0, "n": len(rel)}

    def _no_brief(self) -> str:
        if self.llm is None or not self.llm.has_grok:
            return "With an XAI_API_KEY, Grok writes a market brief here before each open."
        o = self.llm.outage("xai")
        return f"No market brief: Grok is off, {o['reason']}." if o else "Grok writes the next market brief here before the open."

    def snapshot(self, limit: int = 60) -> dict:
        items = sorted(self.items.values(), key=lambda x: x["published"], reverse=True)[:limit]
        b = self.brief or {}
        fresh = bool(b.get("text")) and self._now() - datetime.fromisoformat(b["at"]) < BRIEF_SHOWN
        return {
            "sentiment": self.market_sentiment(),
            "brief": {k: b[k] for k in ("at", "for", "text", "by")} if fresh else None, "no_brief": None if fresh else self._no_brief(),
            "items": [{**{k: v for k, v in it.items() if k != "published"}, "published": it["published"].isoformat()}
                      for it in items],
        }
