"""NSE's end-of-day F&O bhavcopy (UDiFF format, published since July 2024):
every contract's open/high/low/close, settlement price, open interest and
volume for one trading day. The archive host (nsearchives.nseindia.com) also
answers cloud servers that the live NSE website refuses, so it is the data
source for backtesting the options desk on real option prices.

Each day's file is ~40,000 contracts (a 1-2 MB zip); only NIFTY index options
are kept, as a small gzip CSV in the cache folder, so a year of history is
downloaded once.
"""
from __future__ import annotations

import io
import logging
import zipfile
from datetime import date, timedelta
from pathlib import Path

import httpx
import pandas as pd

log = logging.getLogger(__name__)

URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/126.0 Safari/537.36",
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/all-reports-derivatives",
}
FIRST_DAY = date(2024, 7, 8)  # the first UDiFF file
# From this day expiring index options settle on the index's average of 15:00-15:30, no longer on the
# official close: that is now set by an auction after 15:30, a typical 0.16% away (research/close.py).
SETTLES_ON_AVERAGE = date(2026, 12, 7)
COLUMNS = {"XpryDt": "expiry", "StrkPric": "strike", "OptnTp": "type", "OpnPric": "open", "HghPric": "high",
           "LwPric": "low", "ClsPric": "close", "LastPric": "last", "SttlmPric": "settle", "OpnIntrst": "oi",
           "ChngInOpnIntrst": "chg_oi", "TtlTradgVol": "volume", "UndrlygPric": "underlying",
           "NewBrdLotQty": "lot"}


def url(d: date) -> str:
    return URL.format(d=d)


def parse(raw: bytes, symbol: str = "NIFTY") -> pd.DataFrame:
    """Index options on `symbol` from one zipped UDiFF bhavcopy."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        with z.open(z.namelist()[0]) as fh:
            df = pd.read_csv(fh, low_memory=False)
    df.columns = [c.strip() for c in df.columns]
    df = df[(df["FinInstrmTp"].astype(str).str.strip() == "IDO") & (df["TckrSymb"].astype(str).str.strip() == symbol)]
    out = df[list(COLUMNS)].rename(columns=COLUMNS)
    out["expiry"] = pd.to_datetime(out["expiry"]).dt.date
    out["type"] = out["type"].astype(str).str.strip().str[0]  # CE/PE -> C/P
    for c in ("strike", "open", "high", "low", "close", "last", "settle", "oi", "chg_oi", "volume", "underlying", "lot"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    return out.reset_index(drop=True)


class BhavcopyArchive:
    """Downloads and caches the NIFTY slice of each day's bhavcopy."""

    def __init__(self, cache_dir: str | Path, symbol: str = "NIFTY", client: httpx.Client | None = None,
                 today=date.today):
        self.root = Path(cache_dir) / "bhavcopy"
        self.root.mkdir(parents=True, exist_ok=True)
        self.symbol = symbol
        self._client = client
        self._today = today
        self.downloaded = 0
        self.failures: list[str] = []

    def _path(self, d: date) -> Path:
        return self.root / f"{self.symbol}_{d:%Y%m%d}.csv.gz"

    def _none(self, d: date) -> Path:
        return self.root / f"{self.symbol}_{d:%Y%m%d}.none"

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)
        return self._client

    def day(self, d: date) -> pd.DataFrame | None:
        """That day's NIFTY options, or None when NSE has no file (holiday,
        not published yet, or unreachable)."""
        p = self._path(d)
        if p.exists():
            df = pd.read_csv(p)
            df["expiry"] = pd.to_datetime(df["expiry"]).dt.date
            return df
        if self._none(d).exists() or d < FIRST_DAY:
            return None
        try:
            r = self._http().get(url(d))
        except httpx.HTTPError as e:
            self.failures.append(f"{d}: {type(e).__name__}")
            return None
        if r.status_code == 404:
            if d < self._today() - timedelta(days=5):  # a holiday: never ask again
                self._none(d).touch()
            return None
        if r.status_code != 200 or not r.content.startswith(b"PK"):
            self.failures.append(f"{d}: HTTP {r.status_code}")
            return None
        df = parse(r.content, self.symbol)
        self.downloaded += 1
        df.to_csv(p, index=False, compression="gzip")
        return df

    def prefetch(self, days: list[date], workers: int = 4) -> None:
        """Download the days not cached yet, a few at a time."""
        from concurrent.futures import ThreadPoolExecutor
        todo = [d for d in days if not self._path(d).exists() and not self._none(d).exists() and d >= FIRST_DAY]
        if todo:
            self._http()  # one shared client (httpx clients are thread-safe)
            with ThreadPoolExecutor(workers) as ex:
                list(ex.map(self.day, todo))


def settled_at(df: pd.DataFrame | None, expiry: date) -> float | None:
    """The index level NSE settled the options expiring that day at. In the file
    of the expiry day it stands as the settlement price of every one of them."""
    x = df[(df["expiry"] == expiry) & (df["settle"] > 0)] if df is not None else ()
    if not len(x):
        return None
    level = float(x["settle"].mode().iloc[0])
    index = x["underlying"].median()
    shared = (x["settle"] == level).mean() > 0.9  # else these are the options' own prices
    return level if shared and not abs(level / index - 1) > 0.02 else None


def chain_for(df: pd.DataFrame, expiry: date, min_volume: float = 1.0, spot: float | None = None) -> dict | None:
    """The day's chain for one expiry in the shape rank_strategies() expects,
    priced at the close. Strikes that did not trade that day are dropped
    (their 'close' is a stale or theoretical price)."""
    x = df[(df["expiry"] == expiry) & (df["volume"] >= min_volume) & (df["close"] > 0)]
    if x.empty:
        return None
    ce = x[x["type"] == "C"].set_index("strike")
    pe = x[x["type"] == "P"].set_index("strike")
    strikes = sorted(set(ce.index) & set(pe.index))
    if len(strikes) < 10:
        return None
    under = df["underlying"].dropna()
    spot = float(under.median()) if len(under) else spot  # the index level the closing premiums go with
    if not spot:
        return None
    rows = [{"strike": float(k), "ce_ltp": float(ce.at[k, "close"]), "pe_ltp": float(pe.at[k, "close"]),
             "ce_oi": float(ce.at[k, "oi"]), "pe_oi": float(pe.at[k, "oi"]),
             "ce_chg_oi": float(ce.at[k, "chg_oi"]), "pe_chg_oi": float(pe.at[k, "chg_oi"]),
             "ce_iv": None, "pe_iv": None} for k in strikes]
    lot = int(x["lot"].dropna().mode().iloc[0]) if x["lot"].notna().any() else None
    return {"spot": spot, "expiry": expiry.strftime("%d-%b-%Y"), "rows": rows, "source": "NSE bhavcopy",
            "lot_size": lot}


# ---------------------------------------------------------------- implied volatility from closing prices
def parse_all_options(raw: bytes) -> pd.DataFrame:
    """Every option in one bhavcopy: index (IDO) and stock (STO) options."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        with z.open(z.namelist()[0]) as fh:
            df = pd.read_csv(fh, low_memory=False)
    df.columns = [c.strip() for c in df.columns]
    df = df[df["FinInstrmTp"].astype(str).str.strip().isin(("IDO", "STO"))]
    out = df[["TckrSymb", "FinInstrmTp"] + list(COLUMNS)].rename(columns={**COLUMNS, "TckrSymb": "symbol",
                                                                          "FinInstrmTp": "kind"})
    out["symbol"] = out["symbol"].astype(str).str.strip()
    out["kind"] = out["kind"].astype(str).str.strip()
    out["expiry"] = pd.to_datetime(out["expiry"]).dt.date
    out["type"] = out["type"].astype(str).str.strip().str[0]
    for c in ("strike", "close", "settle", "volume", "underlying"):
        out[c] = pd.to_numeric(out[c], errors="coerce")
    return out


def atm_ivs(df: pd.DataFrame, day: date, r: float = 0.065, min_days: int = 3) -> dict[str, dict]:
    """At-the-money implied volatility per underlying, from that day's closing
    prices: the nearest expiry at least `min_days` away, the traded strike
    nearest the underlying, the average of its call and put IVs."""
    from .analytics import implied_vol
    out = {}
    for sym, g in df[(df["close"] > 0)].groupby("symbol"):
        spot = g["underlying"].dropna()
        if spot.empty:
            continue
        s = float(spot.median())
        exps = sorted(e for e in g["expiry"].unique() if (e - day).days >= min_days)
        for exp in exps[:2]:
            x = g[g["expiry"] == exp]
            ce, pe = x[x["type"] == "C"].set_index("strike"), x[x["type"] == "P"].set_index("strike")
            both = sorted(set(ce.index) & set(pe.index), key=lambda k: abs(k - s))
            ivs = []
            t = ((exp - day).days + 0.3) / 365
            for k in both[:2]:
                for kind, tab in (("C", ce), ("P", pe)):
                    row = tab.loc[k]
                    row = row.iloc[0] if isinstance(row, pd.DataFrame) else row
                    if (row.get("volume") or 0) <= 0:
                        continue
                    iv = implied_vol(float(row["close"]), s, float(k), t, r, kind)
                    if iv and 0.03 < iv < 3:
                        ivs.append(iv)
            if ivs:
                out[sym] = {"iv": float(sum(ivs) / len(ivs)), "date": day.isoformat(), "expiry": exp.isoformat(),
                            "spot": s, "kind": str(g["kind"].iloc[0])}
                break
    return out


def latest_implied_vols(cache_dir: str | Path, today: date, client: httpx.Client | None = None,
                        lookback: int = 6) -> dict[str, dict]:
    """Implied vols from the most recent bhavcopy NSE has published, cached
    per day (one 1-2 MB download a day)."""
    import json
    root = Path(cache_dir) / "bhavcopy"
    root.mkdir(parents=True, exist_ok=True)
    c = client
    for back in range(lookback):
        d = today - timedelta(days=back)
        if d.weekday() >= 5 or d < FIRST_DAY:
            continue
        p = root / f"ivs_{d:%Y%m%d}.json"
        if p.exists():
            return json.loads(p.read_text())
        miss = root / f"ivs_{d:%Y%m%d}.none"
        if miss.exists():
            continue
        try:
            c = c or httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)
            resp = c.get(url(d))
        except httpx.HTTPError as e:
            log.info("bhavcopy %s: %s", d, e)
            return {}
        if resp.status_code != 200 or not resp.content.startswith(b"PK"):
            if d < today and resp.status_code == 404:
                miss.touch()  # a holiday, or a weekday before today that will never have a file
            continue
        ivs = atm_ivs(parse_all_options(resp.content), d)
        p.write_text(json.dumps(ivs))
        return ivs
    return {}
