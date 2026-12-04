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
