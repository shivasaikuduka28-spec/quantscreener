"""NSE index constituents, by market-cap segment.

NSE publishes each index's current members as a CSV (company name, industry,
symbol, series, ISIN) on its archives host. These are downloaded at start-up
and cached for a week, so the screener follows index changes on its own. If
NSE can't be reached and nothing is cached, a short built-in list stands in
(marked as such; it is a sample, not the index).

The default India universe is three segments, each ranked against itself:
large caps (Nifty 100), mid caps (Nifty Midcap 100) and small caps (Nifty
Smallcap 100). Wider cuts are a setting away: UNIVERSE=
"large:nifty100,mid:midcap150,small:smallcap250" is the Nifty 500.
"""
from __future__ import annotations

import csv
import io
import logging
import time
from pathlib import Path

import httpx

from ..universe import NIFTY50

log = logging.getLogger(__name__)

URL = "https://nsearchives.nseindia.com/content/indices/{}"
FILES = {
    "nifty50": "ind_nifty50list.csv", "niftynext50": "ind_niftynext50list.csv", "nifty100": "ind_nifty100list.csv",
    "nifty200": "ind_nifty200list.csv", "nifty500": "ind_nifty500list.csv",
    "midcap50": "ind_niftymidcap50list.csv", "midcap100": "ind_niftymidcap100list.csv",
    "midcap150": "ind_niftymidcap150list.csv",
    "smallcap50": "ind_niftysmallcap50list.csv", "smallcap100": "ind_niftysmallcap100list.csv",
    "smallcap250": "ind_niftysmallcap250list.csv", "banknifty": "ind_niftybanklist.csv",
}
INDEX_NAMES = {
    "nifty50": "Nifty 50", "niftynext50": "Nifty Next 50", "nifty100": "Nifty 100", "nifty200": "Nifty 200",
    "nifty500": "Nifty 500", "midcap50": "Nifty Midcap 50", "midcap100": "Nifty Midcap 100",
    "midcap150": "Nifty Midcap 150", "smallcap50": "Nifty Smallcap 50", "smallcap100": "Nifty Smallcap 100",
    "smallcap250": "Nifty Smallcap 250", "banknifty": "Nifty Bank",
}
SEGMENTS = {"large": "Large cap", "mid": "Mid cap", "small": "Small cap"}
DEFAULT_SPEC = "large:nifty100,mid:midcap100,small:smallcap100"
MAX_AGE = 7 * 86400
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    "Accept": "text/csv,text/plain,*/*", "Referer": "https://www.nseindia.com/",
}

# Stand-ins when NSE is unreachable and nothing is cached (and the demo data):
# well-known members as of 2025-26. A sample, not the index.
FALLBACK = {
    "large": {**{s: (s, sec) for s, sec in NIFTY50.items()}, **{s: (s, "Other") for s in (
        "ABB", "ADANIGREEN", "ADANIPOWER", "AMBUJACEM", "BANKBARODA", "BOSCHLTD", "BPCL", "BRITANNIA", "CANBK",
        "CHOLAFIN", "DABUR", "DIVISLAB", "DLF", "DMART", "GAIL", "GODREJCP", "HAL", "HAVELLS", "ICICIGI",
        "IOC", "IRFC", "LICI", "NAUKRI", "PFC", "PIDILITIND", "PNB", "RECLTD", "SIEMENS", "TATAPOWER",
        "TORNTPHARM", "TVSMOTOR", "VEDL")}},
    "mid": {s: (s, "Other") for s in (
        "PERSISTENT", "DIXON", "POLYCAB", "CUMMINSIND", "FEDERALBNK", "IDFCFIRSTB", "AUBANK", "LUPIN", "MPHASIS",
        "VOLTAS", "COFORGE", "PAGEIND", "ASHOKLEY", "INDUSTOWER", "MRF", "SUPREMEIND", "TIINDIA", "PIIND",
        "ASTRAL", "OBEROIRLTY")},
    "small": {s: (s, "Other") for s in (
        "CDSL", "ANGELONE", "BSOFT", "RADICO", "IEX", "CAMS", "NATCOPHARM", "CYIENT", "ZENSARTECH", "RBLBANK",
        "KARURVYSYA", "CESC", "NBCC", "HFCL", "IRCON")},
}


def parse(text: str) -> list[dict]:
    """NSE's index CSV -> [{"symbol", "name", "industry"}] (EQ series only)."""
    rows = []
    for r in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        sym = r.get("symbol")
        if not sym or (r.get("series") and r["series"] != "EQ"):
            continue
        rows.append({"symbol": sym.upper(), "name": r.get("company name") or sym, "industry": r.get("industry") or "Other"})
    return rows


def constituents(key: str, cache_dir: str | Path | None, client: httpx.Client | None = None,
                 max_age: float = MAX_AGE) -> tuple[list[dict], str]:
    """(members, source) with source "nse", "cache" (NSE unreachable, last
    good copy) or "none"."""
    path = Path(cache_dir) / "nse_indices" / FILES[key] if cache_dir else None
    if path is not None and path.exists() and time.time() - path.stat().st_mtime < max_age:
        rows = parse(path.read_text())
        if rows:
            return rows, "nse"
    try:
        c = client or httpx.Client(headers=HEADERS, timeout=20, follow_redirects=True)
        r = c.get(URL.format(FILES[key]))
        r.raise_for_status()
        rows = parse(r.text)
        if len(rows) < 10:
            raise ValueError(f"only {len(rows)} rows")
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(r.text)
        return rows, "nse"
    except Exception as e:
        log.warning("NSE index list %s unavailable: %s", key, e)
    if path is not None and path.exists():
        rows = parse(path.read_text())
        if rows:
            return rows, "cache"
    return [], "none"


def parse_spec(spec: str) -> list[tuple[str, str]]:
    """'large:nifty100,mid:midcap100' -> [("large", "nifty100"), ("mid", "midcap100")]."""
    out = []
    for part in (spec or DEFAULT_SPEC).split(","):
        seg, _, key = part.strip().partition(":")
        seg, key = seg.strip().lower(), key.strip().lower()
        if seg in SEGMENTS and key in FILES:
            out.append((seg, key))
    return out


def is_segment_spec(spec: str | None) -> bool:
    s = (spec or "").strip().lower()
    return s in ("segments", "") or (":" in s and bool(parse_spec(s)))


def resolve(spec: str | None, cache_dir: str | Path | None, live: bool,
            client: httpx.Client | None = None) -> dict:
    """The India universe by segment. A stock in two lists keeps the first
    (larger) segment. Returns universe {symbol: industry}, segments {symbol:
    segment}, names {symbol: company}, and per segment the index and source."""
    pairs = parse_spec(DEFAULT_SPEC if (spec or "").strip().lower() in ("segments", "") else spec)
    universe, segments, names, info = {}, {}, {}, []
    for seg, key in pairs:
        rows, source = constituents(key, cache_dir, client) if live else ([], "none")
        if rows:
            members = {r["symbol"]: (r["name"], r["industry"]) for r in rows}
        elif live:
            members, source = FALLBACK[seg], "built-in sample"
        else:  # demo data: Nifty 50 plus ten names each, to keep it quick
            members = {s: (s, sec) for s, sec in NIFTY50.items()} if seg == "large" else dict(list(FALLBACK[seg].items())[:10])
            source = "demo"
        n = 0
        for sym, (name, industry) in members.items():
            if sym in segments:
                continue
            universe[sym], segments[sym], names[sym] = industry, seg, name
            n += 1
        info.append({"segment": seg, "label": SEGMENTS[seg], "index": INDEX_NAMES[key], "count": n, "source": source})
    bank = set()
    if live:
        rows, _ = constituents("banknifty", cache_dir, client)
        bank = {r["symbol"] for r in rows}
    return {"universe": universe, "segments": segments, "names": names, "info": info, "banknifty": sorted(bank)}
