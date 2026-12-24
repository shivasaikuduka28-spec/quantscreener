"""NSE's end-of-day equity files: every listed stock, every day, as traded.

Yahoo only has today's survivors, and an index list only today's members, so a
backtest on them quietly skips the companies that collapsed, merged or were
dropped. NSE's daily files don't: each one holds whatever traded that day. From
them this module builds a price history (adjusted for splits, bonuses, rights
and demergers through NSE's own adjusted previous close, not for dividends) with
renamed companies joined up, plus the delivery percentage (the share of volume
that changed hands for good, not intraday).

Files, all on NSE's archives host (which also answers cloud servers):
* sec_bhavdata_full: prices, traded value and delivery (recent years)
* cm...bhav / BhavCopy_NSE_CM: prices and ISINs (older years, and the ISINs that
  tell companies from exchange-traded funds and link renamed symbols)

A year of history is one compressed file in the cache folder, so each day is
downloaded once.
"""
from __future__ import annotations

import io
import logging
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

HOST = "https://nsearchives.nseindia.com/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "*/*", "Referer": "https://www.nseindia.com/all-reports",
}
UDIFF_FROM = date(2024, 7, 8)
FULL_FROM = date(2020, 1, 1)  # first year of the files with delivery percentages
SERIES = ("EQ", "BE", "BZ")  # rolling settlement, and trade-to-trade (a stock moved there must stay visible)
COLUMNS = ["symbol", "series", "prev", "open", "high", "low", "close", "volume", "value", "trades", "delivery"]
NUM = COLUMNS[2:]


def full_url(d: date) -> str:
    return f"{HOST}products/content/sec_bhavdata_full_{d:%d%m%Y}.csv"


def cm_url(d: date) -> str:
    if d >= UDIFF_FROM:
        return f"{HOST}content/cm/BhavCopy_NSE_CM_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"
    mon = f"{d:%b}".upper()
    return f"{HOST}content/historical/EQUITIES/{d.year}/{mon}/cm{d:%d}{mon}{d.year}bhav.csv.zip"


def _clean(df: pd.DataFrame, names: dict[str, str]) -> pd.DataFrame:
    df.columns = [str(c).strip().upper() for c in df.columns]
    df = df.rename(columns=names)
    for c in ("symbol", "series"):
        df[c] = df[c].astype(str).str.strip()
    df = df[df["series"].isin(SERIES)].copy()
    for c in NUM:
        df[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    keep = COLUMNS + (["isin"] if "isin" in df else [])
    return df[keep].reset_index(drop=True)


def parse_full(text: str) -> pd.DataFrame:
    """sec_bhavdata_full_DDMMYYYY.csv; traded value is in lakh rupees there."""
    df = _clean(pd.read_csv(io.StringIO(text), skipinitialspace=True, low_memory=False), {
        "SYMBOL": "symbol", "SERIES": "series", "PREV_CLOSE": "prev", "OPEN_PRICE": "open", "HIGH_PRICE": "high",
        "LOW_PRICE": "low", "CLOSE_PRICE": "close", "TTL_TRD_QNTY": "volume", "TURNOVER_LACS": "value",
        "NO_OF_TRADES": "trades", "DELIV_PER": "delivery"})
    df["value"] *= 1e5
    return df


def parse_cm(raw: bytes) -> pd.DataFrame:
    """Either generation of the zipped capital-market bhavcopy, with ISINs."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z, z.open(z.namelist()[0]) as fh:
        df = pd.read_csv(fh, low_memory=False)
    return _clean(df, {
        "SYMBOL": "symbol", "SERIES": "series", "PREVCLOSE": "prev", "OPEN": "open", "HIGH": "high", "LOW": "low",
        "CLOSE": "close", "TOTTRDQTY": "volume", "TOTTRDVAL": "value", "TOTALTRADES": "trades", "ISIN": "isin",
        "TCKRSYMB": "symbol", "SCTYSRS": "series", "PRVSCLSGPRIC": "prev", "OPNPRIC": "open", "HGHPRIC": "high",
        "LWPRIC": "low", "CLSPRIC": "close", "TTLTRADGVOL": "volume", "TTLTRFVAL": "value",
        "TTLNBOFTXSEXCTD": "trades"})


class EquityArchive:
    """Downloads NSE's daily equity files and keeps one compressed file a year."""

    def __init__(self, root: str | Path, client: httpx.Client | None = None, today=date.today, pause: float = 1.0):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._client, self._today, self._pause = client, today, pause
        self.failures: list[str] = []
        self.downloaded = 0

    # ---------------------------------------------------------- one day
    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(headers=HEADERS, timeout=40, follow_redirects=True)
        return self._client

    def _get(self, url: str) -> bytes | None | bool:
        """File contents; None when NSE has no such file (a holiday); False when
        it could not be fetched (worth trying again another time)."""
        for attempt in range(4):
            try:
                r = self._http().get(url)
                if r.status_code == 404:
                    return None
                if r.status_code == 200 and len(r.content) > 500 and not r.content.lstrip()[:1] == b"<":
                    self.downloaded += 1
                    return r.content
                why = f"HTTP {r.status_code}, {len(r.content)} bytes"
            except httpx.HTTPError as e:
                why = type(e).__name__
            time.sleep(self._pause * 2 ** attempt)
        self.failures.append(f"{url.rsplit('/', 1)[-1]}: {why}")
        return False

    def fetch_day(self, d: date) -> pd.DataFrame | None | bool:
        """That day's equities (None: no session, False: failed)."""
        raw = self._get(full_url(d)) if d >= FULL_FROM else None
        if raw:
            try:
                return parse_full(raw.decode("utf-8", errors="replace"))
            except Exception as e:
                self.failures.append(f"{d} full file unreadable: {e}")
        if raw is None and d >= FULL_FROM and d.weekday() >= 5:
            return None  # an ordinary weekend
        raw2 = self._get(cm_url(d))  # older years have no delivery file
        if raw2:
            try:
                return parse_cm(raw2).drop(columns="isin", errors="ignore")
            except Exception as e:
                self.failures.append(f"{d} bhavcopy unreadable: {e}")
                return False
        return False if raw is False or raw2 is False else None

    # ---------------------------------------------------------- years
    def _path(self, year: int) -> Path:
        return self.root / f"eq_{year}.pkl.gz"

    def _load(self, year: int) -> dict:
        p = self._path(year)
        if p.exists():
            try:
                return pd.read_pickle(p)
            except Exception as e:
                log.warning("unreadable %s: %s", p, e)
        return {"days": {}, "closed": set()}

    def _save(self, year: int, rec: dict):
        p = self._path(year)
        tmp = p.with_suffix(".tmp.gz")
        pd.to_pickle(rec, tmp, compression={"method": "gzip", "compresslevel": 4})
        tmp.replace(p)

    def update(self, start: date, end: date | None = None, workers: int = 6, log_fn=None) -> int:
        """Download every session between start and end that isn't cached yet
        (weekends included: budget days and Diwali sessions fall on them)."""
        end = min(end or self._today(), self._today())
        n = 0
        for year in range(start.year, end.year + 1):
            rec = self._load(year)
            a, b = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
            todo = [a + timedelta(days=i) for i in range((b - a).days + 1)]
            todo = [d for d in todo if d not in rec["days"] and d not in rec["closed"]]
            if not todo:
                continue
            with ThreadPoolExecutor(workers) as ex:
                for d, df in zip(todo, ex.map(self.fetch_day, todo)):
                    if df is None:
                        if d < self._today() - timedelta(days=5):
                            rec["closed"].add(d)
                    elif df is not False and len(df) > 100:
                        for c in NUM:
                            df[c] = df[c].astype("float32" if c in ("trades", "delivery") else "float64")
                        rec["days"][d] = df
                        n += 1
            self._save(year, rec)
            if log_fn:
                log_fn(f"{year}: {len(rec['days'])} sessions on file")
        return n

    def isins(self, start: date, end: date | None = None) -> pd.DataFrame:
        """(date, symbol, isin) from one ISIN-bearing file a month."""
        p = self.root / "isins.pkl.gz"
        have = pd.read_pickle(p) if p.exists() else {}
        end = min(end or self._today(), self._today())
        months = pd.period_range(start, end, freq="M")
        todo = [m for m in months if str(m) not in have]

        def one(m):
            first = m.start_time.date()
            for i in range(12):
                d = first + timedelta(days=i)
                if d > end:
                    break
                if d.weekday() >= 5:
                    continue
                raw = self._get(cm_url(d))
                if raw:
                    df = parse_cm(raw)[["symbol", "isin"]].drop_duplicates("symbol")
                    return str(m), df.assign(date=pd.Timestamp(d))
            return str(m), None
        with ThreadPoolExecutor(4) as ex:
            for m, df in ex.map(one, todo):
                if df is not None:
                    have[m] = df
        pd.to_pickle(have, p, compression="gzip")
        return pd.concat(have.values(), ignore_index=True) if have else pd.DataFrame(columns=["symbol", "isin", "date"])

    def long(self, start: date, end: date | None = None) -> pd.DataFrame:
        """Every cached row between two dates: one line per stock and day."""
        end = end or self._today()
        out = []
        for year in range(start.year, end.year + 1):
            for d, df in sorted(self._load(year)["days"].items()):
                if start <= d <= end:
                    out.append(df.assign(date=pd.Timestamp(d)))
        if not out:
            return pd.DataFrame(columns=[*COLUMNS, "date"])
        df = pd.concat(out, ignore_index=True)
        # a stock that changed series mid-day appears twice: keep the busier line
        return df.sort_values("value").drop_duplicates(["date", "symbol"], keep="last")


# ------------------------------------------------------------------ history
def companies(isins: pd.DataFrame) -> tuple[dict[str, str], set[str]]:
    """({old symbol: latest symbol} for renamed companies, {symbols that are
    funds}). NSE keeps a company's ISIN when its symbol changes, and ISINs of
    funds start with INF, of companies with INE."""
    x = isins.dropna().sort_values("date")
    funds = set(x.loc[~x["isin"].astype(str).str.startswith("INE"), "symbol"])
    rename = {}
    for _, g in x[x["isin"].astype(str).str.startswith("INE")].groupby("isin"):
        syms = list(dict.fromkeys(g["symbol"]))
        if len(syms) > 1:
            last = syms[-1]
            seen_last = g.loc[g["symbol"] == last, "date"].min()
            for s in syms[:-1]:
                # the old symbol must be gone once the new one trades
                if g.loc[g["symbol"] == s, "date"].max() < seen_last:
                    rename[s] = last
    return rename, funds


def panels(long: pd.DataFrame, rename: dict[str, str] | None = None, exclude: set[str] | None = None,
           min_factor: float = 0.005) -> dict[str, pd.DataFrame]:
    """Wide, adjusted (date x symbol) frames: open, high, low, close, volume,
    value (rupees traded), delivery (percent), plus `raw_close` as quoted.

    NSE's file gives each day's previous close already adjusted on the day a
    split, bonus, rights issue or demerger takes effect. The ratio between it
    and the close actually recorded the day before is the adjustment factor."""
    df = long
    if exclude:
        df = df[~df["symbol"].isin(exclude)]
    if rename:
        df = df.assign(symbol=df["symbol"].replace(rename))
        df = df.sort_values("value").drop_duplicates(["date", "symbol"], keep="last")
    w = {c: df.pivot(index="date", columns="symbol", values=c).sort_index()
         for c in ("open", "high", "low", "close", "prev", "volume", "value", "delivery")}
    close = w["close"]
    last = close.ffill().shift()  # the last close on file before this session
    f = (w["prev"] / last).where(close.notna() & last.notna())
    f = f.where((f - 1).abs() > min_factor, 1.0).fillna(1.0)
    f = f.clip(0.005, 200)
    # everything before an event is multiplied by its factor: cumulative product from the right
    after = f.iloc[::-1].cumprod().iloc[::-1]
    adj = after.shift(-1).fillna(1.0)
    out = {c: w[c] * adj for c in ("open", "high", "low", "close")}
    out["volume"] = w["volume"] / adj
    out["value"], out["delivery"], out["raw_close"], out["factor"] = w["value"], w["delivery"], close, f
    return out


def liquid_universe(p: dict[str, pd.DataFrame], n: int = 300, window: int = 126, min_history: int = 250,
                    min_price: float = 20.0) -> pd.DataFrame:
    """Which stocks an investor could have picked on each day, using only what
    was known then: the n most traded (median rupee value over six months, set
    at each month's start) with a year of history. Returns the liquidity rank
    (1 = most traded) as a date x symbol frame, NaN when not in the universe."""
    v = p["value"].fillna(0.0)
    med = v.rolling(window, min_periods=window // 2).median()
    hist = p["close"].notna().cumsum()
    ok = (hist >= min_history) & (p["raw_close"].ffill() >= min_price) & p["close"].notna()
    dates = v.index
    first = pd.Series(dates, index=dates).groupby([dates.year, dates.month]).transform("min")
    rank = med.where(ok).rank(axis=1, ascending=False)
    rank = rank.where(rank <= n)
    monthly = rank[dates == first.to_numpy()].reindex(dates, method="ffill")
    return monthly.where(p["close"].notna())
