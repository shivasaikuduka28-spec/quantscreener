"""Real-time market news: free RSS feeds from Indian financial media and Google
News, de-duplicated, mapped to stocks and scored for sentiment and impact.

Scoring has two tiers:
1. A finance-tuned lexicon with negation handling (always on, no key needed).
2. Grok, when XAI_API_KEY is set: batches of new headlines are scored for
   sentiment, market impact and affected symbols, and Grok writes a short
   market brief using live web + X search.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime

import numpy as np

from ..data.base import IST, now_ist
from ..universe import NIFTY50

log = logging.getLogger(__name__)

FEEDS = {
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
            "slashes": -1.5, "cuts guidance": -2, "layoffs": -1})
NEGATORS = {"not", "no", "never", "fails", "without", "despite", "halts"}

# Phrases that allow words in between, and India-specific macro logic a plain
# lexicon gets backwards (falling crude and a stronger rupee help Indian equities).
_UP = r"(?:rises?|rose|jumps?|surges?|soars?|climbs?|gains?|spikes?|higher|up|firms?|hardens?)"
_DOWN = r"(?:falls?|fell|drops?|slips?|slides?|declines?|eases?|dips?|plunges?|tumbles?|lower|down|softens?|cools?)"
PATTERNS: list[tuple[str, float]] = [
    (r"\b(?:bags?|wins?|secures?|receives?|bagged|won)\b.{0,40}\b(?:orders?|contracts?|deals?)\b", 2.0),
    (r"\b(?:profit|earnings|revenue|sales|ebitda)\b.{0,25}\b" + _UP, 2.0),
    (r"\b(?:profit|earnings|revenue|sales|ebitda)\b.{0,25}\b" + _DOWN, -2.0),
    (r"\b(?:crude|brent|oil prices?)\b.{0,25}\b" + _DOWN, 3.0),
    (r"\b(?:crude|brent|oil prices?)\b.{0,25}\b" + _UP, -3.0),
    (r"\brupee\b.{0,25}\b(?:strengthens|gains?|rises?|surges?|appreciates?|firms?)", 1.0),
    (r"\brupee\b.{0,25}\b(?:weakens|falls?|slips?|depreciates?|record low|hits? low)", -1.5),
    (r"\b(?:us |treasury |bond )?yields?\b.{0,15}\b" + _UP, -2.5),
    (r"\b(?:us |treasury |bond )?yields?\b.{0,15}\b" + _DOWN, 2.5),
    (r"\b(?:inflation|cpi|wpi)\b.{0,25}\b" + _DOWN, 3.0),
    (r"\b(?:inflation|cpi|wpi)\b.{0,25}\b" + _UP, -3.0),
    (r"\b(?:india )?vix\b.{0,20}\b" + _UP, -4.0),  # outweighs the generic "surges"
    (r"\b(?:fiis?|fpis?|foreign investors?)\b.{0,25}\b(?:buy|bought|net buyers?|pump|inflows?)", 1.5),
    (r"\b(?:fiis?|fpis?|foreign investors?)\b.{0,25}\b(?:sell|sold|net sellers?|pull out|dump|outflows?)", -1.5),
    (r"\b(?:repo rate|rates?)\b.{0,20}\b(?:cut|cuts|lowered|reduced)\b", 2.0),
    (r"\b(?:rbi|fed)\b.{0,30}\b(?:cuts?|lowers?)\b.{0,15}\brates?\b", 2.0),
    (r"\b(?:rbi|fed)\b.{0,30}\b(?:hikes?|raises?)\b.{0,15}\brates?\b", -2.0),
    (r"\bupgrades?\b.{0,40}\b(?:target|rating)\b", 1.0),
    (r"\bdowngrades?\b.{0,40}\b(?:target|rating)\b", -1.0),
]
HIGH_IMPACT = {
    "rbi": 1.0, "repo": 1.0, "fed": 0.9, "fomc": 0.9, "budget": 1.0, "gdp": 0.8, "inflation": 0.8, "cpi": 0.8,
    "war": 1.0, "election": 0.9, "fii": 0.7, "fpi": 0.7, "crude": 0.6, "tariff": 0.8, "sebi": 0.7,
    "results": 0.6, "earnings": 0.6, "q1": 0.5, "q2": 0.5, "q3": 0.5, "q4": 0.5, "nifty": 0.5,
    "sensex": 0.5, "rupee": 0.5, "monsoon": 0.4, "us market": 0.6, "wall street": 0.6, "china": 0.5,
}

ALIASES = {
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


def lexicon_sentiment(text: str) -> float:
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
    for pat, w in PATTERNS:
        if re.search(pat, t):
            score += w
            hits += 1
    if not hits:
        return 0.0
    return float(math.tanh(score / 3))


def impact_weight(text: str) -> float:
    t = text.lower()
    return float(min(1.0, 0.3 + max([w for k, w in HIGH_IMPACT.items() if re.search(rf"\b{re.escape(k)}\b", t)], default=0.0)))


def match_symbols(text: str) -> list[str]:
    t = " " + text.lower() + " "
    out = []
    for sym, names in ALIASES.items():
        if any(re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", t) for n in names):
            out.append(sym)
    return out


class NewsEngine:
    def __init__(self, settings, llm, store, synthetic: bool = False):
        self.s = settings
        self.llm = llm
        self.store = store
        self.synthetic = synthetic
        self.items: dict[str, dict] = {}
        self.brief: dict | None = None
        self._lock = threading.Lock()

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
            title = re.sub(r"\s+", " ", e.get("title", "")).strip()
            if not title:
                continue
            try:
                ts = parsedate_to_datetime(e.get("published") or e.get("updated")).astimezone(IST)
            except Exception:
                ts = now_ist()
            summary = re.sub(r"<[^>]+>", " ", e.get("summary", ""))[:400]
            out.append({"title": title, "summary": summary, "link": e.get("link"), "source": name, "published": ts})
        return out

    def _synthetic_items(self) -> list[dict]:
        rng = np.random.default_rng(int(now_ist().strftime("%Y%m%d%H")))
        templates = [
            "Nifty {d} as FIIs {f} ahead of RBI policy", "{c} shares {d} after Q3 results {b} estimates",
            "Brokerage {u} {c} with higher target price", "Crude oil {d} on global demand {w}",
            "Rupee {d} against dollar as US yields {m}", "{c} bags large order worth Rs 2,000 crore",
            "SEBI probe into {c} unit, stock under pressure", "Wall Street rallies overnight; Asian markets open higher",
        ]
        syms = list(NIFTY50)
        out = []
        for i in range(12):
            tpl = templates[rng.integers(len(templates))]
            c = ALIASES.get(syms[rng.integers(len(syms))], ["company"])[0].title()
            title = tpl.format(d=rng.choice(["rises", "falls", "surges", "slips"]), f=rng.choice(["buy", "sell"]),
                               c=c, b=rng.choice(["beat", "miss"]), u=rng.choice(["upgrades", "downgrades"]),
                               w=rng.choice(["optimism", "concerns"]), m=rng.choice(["rise", "ease"]))
            out.append({"title": title, "summary": "", "link": None, "source": "synthetic",
                        "published": now_ist() - timedelta(minutes=int(rng.integers(0, 600)))})
        return out

    # ------------------------------------------------------------
    def refresh(self, extra_queries: list[str] | None = None) -> dict:
        if self.synthetic:
            raw = self._synthetic_items()
        else:
            feeds = dict(FEEDS)
            for q in extra_queries or []:
                feeds[f"Google News: {q}"] = (
                    f"https://news.google.com/rss/search?q={q.replace(' ', '+')}+when:2d&hl=en-IN&gl=IN&ceid=IN:en")
            with ThreadPoolExecutor(max_workers=8) as ex:
                raw = [x for lst in ex.map(lambda kv: self._fetch_feed(*kv), feeds.items()) for x in lst]
        new = []
        with self._lock:
            for it in raw:
                key = hashlib.sha1(re.sub(r"[^a-z0-9]", "", it["title"].lower())[:80].encode()).hexdigest()[:16]
                if key in self.items:
                    continue
                text = f"{it['title']}. {it['summary']}"
                it.update({"id": key, "sentiment": lexicon_sentiment(text), "impact": impact_weight(text),
                           "symbols": match_symbols(text), "scored_by": "lexicon"})
                self.items[key] = it
                new.append(it)
            cutoff = now_ist() - timedelta(days=3)
            self.items = {k: v for k, v in self.items.items() if v["published"] >= cutoff}
        if new and self.llm and self.llm.has_grok:
            self._grok_score(new)
        for it in new:
            self.store.save_news(it)
        if self.llm and self.llm.has_grok and (self.brief is None or
                                               (now_ist() - datetime.fromisoformat(self.brief["at"])).total_seconds() > 1800):
            self._grok_brief()
        return self.snapshot()

    def _grok_score(self, items: list[dict]) -> None:
        for i in range(0, len(items), 40):
            batch = items[i:i + 40]
            lines = "\n".join(f"{j}. {it['title']}" for j, it in enumerate(batch))
            res = self.llm.json_task(
                "You are a sell-side Indian equity strategist scoring headlines for their likely effect on "
                "prices over the next 1-2 sessions. Be calibrated: most headlines are noise (impact < 0.3).",
                "Score each headline. Return JSON {\"items\": [{\"i\": index, \"sentiment\": -1..1, "
                "\"impact\": 0..1, \"symbols\": [NSE symbols affected], \"market_wide\": true/false}]}\n\n" + lines,
            )
            if not isinstance(res, dict):
                continue
            for row in res.get("items", []):
                try:
                    it = batch[int(row["i"])]
                    it["sentiment"] = float(np.clip(row.get("sentiment", it["sentiment"]), -1, 1))
                    it["impact"] = float(np.clip(row.get("impact", it["impact"]), 0, 1))
                    syms = [s for s in row.get("symbols", []) if s in NIFTY50]
                    it["symbols"] = sorted(set(it["symbols"]) | set(syms))
                    it["market_wide"] = bool(row.get("market_wide", False))
                    it["scored_by"] = "grok"
                except (KeyError, ValueError, IndexError, TypeError):
                    continue

    def _grok_brief(self) -> None:
        txt = self.llm.grok(
            "You are a real-time Indian markets desk analyst. Be concise, factual, cite sources inline.",
            "Using live web and X search, summarise in <=8 bullets what is moving Nifty/Bank Nifty right now: "
            "global cues (US futures, Asia, crude, dollar, yields), FII/DII flows, RBI/government policy, major "
            "corporate news, and option-market positioning. End with a one-line bias for the next session "
            "(bullish/bearish/neutral) and the key risk.",
            live_search=True, max_tokens=1500,
        )
        if txt:
            self.brief = {"at": now_ist().isoformat(), "text": txt, "by": "grok"}

    # ------------------------------------------------------------
    def market_sentiment(self, halflife_hours: float = 6.0) -> dict:
        now = now_ist()
        num = den = 0.0
        for it in self.items.values():
            age = max((now - it["published"]).total_seconds() / 3600, 0)
            w = it["impact"] * 0.5 ** (age / halflife_hours)
            if it.get("symbols") and not it.get("market_wide"):
                w *= 0.4  # single-stock stories matter less for the index
            num += w * it["sentiment"]
            den += w
        score = num / den if den else 0.0
        conf = 1 - math.exp(-den / 3)
        return {"score": float(score * conf), "raw": float(score), "confidence": float(conf), "n": len(self.items)}

    def symbol_sentiment(self, sym: str) -> dict:
        rel = [it for it in self.items.values() if sym in it.get("symbols", [])]
        if not rel:
            return {"score": 0.0, "n": 0}
        w = np.array([it["impact"] for it in rel])
        s = np.array([it["sentiment"] for it in rel])
        return {"score": float((w * s).sum() / w.sum()), "n": len(rel)}

    def snapshot(self, limit: int = 60) -> dict:
        items = sorted(self.items.values(), key=lambda x: x["published"], reverse=True)[:limit]
        return {
            "sentiment": self.market_sentiment(),
            "brief": self.brief,
            "items": [{**{k: v for k, v in it.items() if k != "published"}, "published": it["published"].isoformat()}
                      for it in items],
        }
