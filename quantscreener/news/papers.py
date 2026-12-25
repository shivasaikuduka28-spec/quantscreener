"""Who wrote a headline. Google News mixes newsrooms with sites whose pages are generated from prices
and filings, or written to be found: "share price target 2030", last quarter's results under today's
date. A newsroom can say why a stock moved. Generated pages are left out altogether."""
from __future__ import annotations

import re

NEWSROOMS = re.compile(
    r"economic ?times|\bet ?(?:now|cfo|markets?|bfsi|energyworld|auto|telecom|healthworld|legalworld|retail|realty|infra|government|manufacturing)\b|moneycontrol|business[- ]?standard|\b(?:live)?mint\b|ndtv|bloomberg|reuters|business ?line|\bthe hindu\b|cnbc|"
    r"business today|india today|financial express|times of india|hindustan ?times|indian express|press trust|\bpti\b|\bani\b|\bians\b|the ?print\b|zee ?(?:business|news|biz)|fortune|outlook|businessworld|forbes|"
    r"telegraph|tribune|\bthe week\b|rediff|news18|times now|investing\.com|upstox|moneylife|free press journal|mid-?day|deccan|millennium ?post|statesman|dd (?:news|india)|india tv|the ken\b|inc42|entrackr|yourstory|"
    r"marketwatch|wall street journal|\bwsj\b|barron|financial times|yahoo!? finance|associated press|\bap news\b|\bcnn\b|new york times|nytimes|washington post|business insider|fox business|investor'?s business daily|"
    r"axios|techcrunch|the verge|seeking alpha|\bthe guardian\b|\bbbc\b|nikkei|benzinga|thestreet|politico|stat news|fierce ?(?:pharma|biotech)|endpoints", re.I)
GENERATED = re.compile(
    r"univest|multibagg|scanx|kalkine|markets ?mojo|nifty ?trader|alice ?blue|ad[- ]?hoc[- ]news|trading ?key|guru ?focus|howl\.link|primexbt|sangri today|gotrade|flipitmoney|market ?beat|tip ?ranks|simply wall|"
    r"stock ?traders ?daily|defense ?world|meyka|kavout|timothy ?sykes|stockstotrade|trefis|intellectia|quiver ?quant|chartmill|stockinvest|coincodex|bitget|mexc", re.I)


def publisher(title: str, source: str) -> str:
    """Google News ends a headline with who wrote it; a feed's name says it."""
    return title.rsplit(" - ", 1)[-1].strip() if (source or "").startswith("Google News") and " - " in title else source or ""


def newsroom(title: str, source: str) -> bool:
    return bool(NEWSROOMS.search(publisher(title, source)))


def generated(title: str, source: str) -> bool:
    return bool(GENERATED.search(publisher(title, source)))
