"""NSE's end-of-day equity files: every listed stock, every day, as traded.

Yahoo only has today's survivors, and an index list only today's members, so a
backtest on them quietly skips the companies that collapsed, merged or were
dropped. NSE's daily files don't: each one holds whatever traded that day. From
them this module builds a price history (adjusted for splits, bonuses, rights,
demergers and dividends from NSE's list of corporate actions, each one checked
against the price gap it should have left) with renamed companies joined up, plus
the delivery percentage (the share of volume that changed hands for good, not
intraday).

Files, on NSE's archives host (which also answers cloud servers) unless noted:
* sec_bhavdata_full: prices, traded value and delivery (recent years). Asked for
  a holiday, NSE sends the session before it again: such copies are dropped.
* cm...bhav / BhavCopy_NSE_CM: prices and ISINs (older years, and the ISINs that
  tell companies from exchange-traded funds and link renamed symbols)
* corporates-corporateActions on www.nseindia.com: ex-dates and terms

A year of history is one compressed file in the cache folder, so each day is
downloaded once.
"""
from __future__ import annotations

import io
import logging
import math
import os
import re
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from .base import RESULTS_WORDS

log = logging.getLogger(__name__)

HOST = "https://nsearchives.nseindia.com/"
ACTIONS_URL = "https://www.nseindia.com/api/corporates-corporateActions"
MEETINGS_URL = "https://www.nseindia.com/api/corporate-board-meetings"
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


def file_day(text: str) -> date | None:
    """The session a full file is really for (its DATE1 column)."""
    head, _, rest = text.partition("\n")
    cols = [c.strip().upper() for c in head.split(",")]
    row = rest.partition("\n")[0].split(",")
    try:
        return pd.to_datetime(row[cols.index("DATE1")].strip(), format="%d-%b-%Y").date()
    except (ValueError, IndexError):
        return None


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
            text = raw.decode("utf-8", errors="replace")
            if (file_day(text) or d) != d:
                return None  # a holiday: NSE repeats the last session's file
            try:
                return parse_full(text)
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

    @staticmethod
    def _write(rec, p: Path):
        tmp = p.with_suffix(f".{os.getpid()}.tmp.gz")  # another process may be reading the file right now
        pd.to_pickle(rec, tmp, compression={"method": "gzip", "compresslevel": 4})
        tmp.replace(p)

    def _save(self, year: int, rec: dict):
        self._write(rec, self._path(year))

    @staticmethod
    def _drop_repeats(rec: dict) -> int:
        """Remove days that are a copy of the session before (saved by an
        earlier version from what NSE sends for holidays)."""
        last, gone = None, []
        for d in sorted(rec["days"]):
            df = rec["days"][d].drop_duplicates(["symbol", "series"]).set_index(["symbol", "series"])[["close", "volume"]]
            if last is not None:
                j = df.join(last, how="inner", rsuffix="_1")
                same = (j["close"] == j["close_1"]) & (j["volume"] == j["volume_1"])
                if len(j) > 50 and same.mean() > 0.9:
                    gone.append(d)
                    continue
            last = df
        for d in gone:
            del rec["days"][d]
            rec["closed"].add(d)
        return len(gone)

    def update(self, start: date, end: date | None = None, workers: int = 6, log_fn=None) -> int:
        """Download every session between start and end that isn't cached yet
        (weekends included: budget days and Diwali sessions fall on them)."""
        end = min(end or self._today(), self._today())
        n = 0
        for year in range(start.year, end.year + 1):
            rec = self._load(year)
            if year >= FULL_FROM.year and rec["days"] and not rec.get("clean"):
                k = self._drop_repeats(rec)
                rec["clean"] = True
                self._save(year, rec)
                if log_fn:
                    log_fn(f"{year}: {k} repeated files dropped")
            rec["clean"] = True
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
        if todo:
            self._write(have, p)
        return pd.concat(have.values(), ignore_index=True) if have else pd.DataFrame(columns=["symbol", "isin", "date"])

    def _by_period(self, file: str, url: str, fields: list[str], start: date, end: date, freq: str) -> pd.DataFrame:
        """Rows of one of NSE's dated lists, asked for a period at a time. Past
        periods are kept on disk; the current and later ones are asked for again."""
        p = self.root / file
        have = pd.read_pickle(p) if p.exists() else {}
        now = pd.Period(self._today(), freq=freq)
        todo = [q for q in pd.period_range(start, end, freq=freq) if str(q) not in have or q >= now]

        def get(q):
            why = ""
            for attempt in range(4):
                try:
                    r = self._http().get(f"{url}?index=equities&from_date={q.start_time:%d-%m-%Y}&to_date={q.end_time:%d-%m-%Y}")
                    rows = r.json() if r.status_code == 200 else None
                    if isinstance(rows, list):
                        return pd.DataFrame([[x.get(c) for c in fields] for x in rows], columns=fields)
                    why = f"HTTP {r.status_code}"
                except (httpx.HTTPError, ValueError) as e:
                    why = type(e).__name__
                time.sleep(self._pause * 2 ** attempt)
            self.failures.append(f"{file} {q}: {why}")
        if todo:
            try:  # one session for all threads, with the cookies the site hands out
                self._http().get(HEADERS["Referer"])
            except httpx.HTTPError as e:
                log.info("NSE session: %s", e)
            with ThreadPoolExecutor(4) as ex:
                have.update({str(q): df for q, df in zip(todo, ex.map(get, todo)) if df is not None})
            self._write(have, p)
        parts = [df for df in have.values() if len(df)]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=fields)

    def actions(self, start: date, end: date | None = None) -> pd.DataFrame:
        """NSE's corporate actions with an ex-date in the range: date, symbol,
        face, text."""
        df = self._by_period("actions_q.pkl.gz", ACTIONS_URL, ["exDate", "symbol", "series", "faceVal", "subject"], start,
                             end or self._today() + timedelta(days=20), "Q").set_axis(["date", "symbol", "series", "face", "text"], axis=1)
        df = df[df["series"].isin(SERIES)]
        df["date"] = pd.to_datetime(df["date"], format="%d-%b-%Y", errors="coerce")
        df["face"] = pd.to_numeric(df["face"], errors="coerce")
        return df.dropna(subset=["date", "symbol", "text"])[["date", "symbol", "face", "text"]].drop_duplicates(["date", "symbol", "text"]).reset_index(drop=True)

    def results_days(self, start: date, end: date | None = None) -> pd.DataFrame:
        """Board meetings called to approve financial results: date, symbol.
        Companies publish the results on that day, during or after trading."""
        df = self._by_period("meetings_m.pkl.gz", MEETINGS_URL, ["bm_date", "bm_symbol", "bm_purpose", "bm_desc"], start,
                             end or self._today() + timedelta(days=45), "M")
        text = (df["bm_purpose"].fillna("") + " " + df["bm_desc"].fillna("")).str.lower()
        df = df[text.str.contains(RESULTS_WORDS, regex=True)]
        out = pd.DataFrame({"date": pd.to_datetime(df["bm_date"], format="%d-%b-%Y", errors="coerce"), "symbol": df["bm_symbol"]})
        return out.dropna().drop_duplicates().sort_values(["date", "symbol"]).reset_index(drop=True)

    def cached(self, days: list[date]) -> dict[date, pd.DataFrame]:
        """Those of these days that are on file, by symbol."""
        have = {y: self._load(y)["days"] for y in {d.year for d in days}}
        return {d: have[d.year][d].sort_values("value").drop_duplicates("symbol", keep="last").set_index("symbol") for d in days if d in have[d.year]}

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


_SPLIT = re.compile(r"(?:face\s*value|\bf\.?\s*v\b|sub.?\s*div|split|splt|consolidat)\D*(\d+(?:\.\d+)?)\D*?\bto\b\D*?(\d+(?:\.\d+)?)")
_BONUS = re.compile(r"bonus[^:\d]*(\d+)\s*:\s*(\d+)")
_RIGHTS = re.compile(r"\bri?gh?ts?\b[^:\d]*(\d+)\s*:\s*(\d+)")
_PREMIUM = re.compile(r"prem\w*\D*?(\d+(?:\.\d+)?)")
_DIV_RS = re.compile(r"div(?!ision)\w*[^/\d%]*?r[se]\.?\s*(\d+(?:\.\d+)?)")
_DIV_PCT = re.compile(r"div(?!ision)\w*[^/\d]*?(\d+(?:\.\d+)?)\s*%")
_DEMERGE = re.compile(r"demerg|de-merg|spin|scheme|arrangement|hive|carve|reduction")
# demergers missing from NSE's list: the opening gap is the business that left, not a loss
UNLISTED_SCHEMES = {("ADANIENT", "2015-06-03")}  # ports, power and transmission went to shareholders
_NOT_SHARES = re.compile(r"debenture|\bncd|\bfcd|\bccd|preference|\bpref|ncrps")
# splits and bonuses worth recognising from the price alone
USUAL = np.log([1 / 2, 1 / 3, 1 / 4, 1 / 5, 1 / 6, 1 / 10, 1 / 20, 1 / 50, 1 / 100, 2 / 3, 2 / 5, 3 / 5, 2, 5, 10, 100])


def parse_action(text: str, face: float | None = None) -> list[tuple[str, float, float]]:
    """What one line of NSE's list does to the price: (kind, a, b) with
    split = the factor; rights = (new shares per share held, issue price);
    dividend = rupees a share; demerger = size not stated."""
    t = " ".join(str(text).lower().replace(",", "").split())
    face = face if face is not None and face == face and face > 0 else None
    out = []
    m = _SPLIT.search(t)
    if m and float(m[1]) > 0 and float(m[2]) > 0 and m[1] != m[2]:
        out.append(("split", float(m[2]) / float(m[1]), 0.0))
    m = _BONUS.search(t)
    if m and int(m[1]) and int(m[2]) and not _NOT_SHARES.search(t):
        out.append(("split", int(m[2]) / (int(m[1]) + int(m[2])), 0.0))
    m = _RIGHTS.search(t)
    if m and int(m[1]) and int(m[2]) and not _NOT_SHARES.search(t):
        prem = _PREMIUM.search(t)
        if prem or " par" in t:
            out.append(("rights", int(m[1]) / int(m[2]), (float(prem[1]) if prem else 0.0) + (face or 0.0)))
    div = sum(float(x) for x in _DIV_RS.findall(t))
    if not div and face:
        div = sum(float(x) for x in _DIV_PCT.findall(t)) / 100 * face
    if div > 0:
        out.append(("dividend", div, 0.0))
    if _DEMERGE.search(t) and not any(k == "split" for k, *_ in out):
        out.append(("demerger", 0.0, 0.0))
    return out


def adjustment_factors(raw: dict[str, pd.DataFrame], actions: pd.DataFrame | None, notes: list | None = None) -> pd.DataFrame:
    """date x stock factors: what prices before that session are multiplied by.

    A stated split or bonus must fit the gap at the open (it may have taken
    effect a few sessions either side of the stated day). A gap that no line
    explains but is the size of a usual split counts as one. Every other gap
    is a real move and stays."""
    notes = [] if notes is None else notes
    dates, symbols = raw["close"].index, list(raw["close"].columns)
    close, op = raw["close"].to_numpy(float), raw["open"].to_numpy(float)
    T, N = close.shape
    f, have = np.ones((T, N)), np.isfinite(close)
    prev = raw["close"].ffill().shift().to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = np.log(np.where(op > 0, op, close) / prev)
    col, day, done = {s: j for j, s in enumerate(symbols)}, dates.to_numpy(), set()
    lines = [] if actions is None else actions[["date", "symbol", "face", "text"]].itertuples(index=False)
    for d, sym, face, text in lines:
        j = col.get(sym)
        t = int(np.searchsorted(day, np.datetime64(d)))
        while j is not None and t < T and not have[t, j]:
            t += 1
        if j is None or t >= T or not np.isfinite(gap[t, j]) or (dates[t] - pd.Timestamp(d)).days > 20:
            continue
        for kind, a, b in parse_action(text, face):
            pv, k = prev[t, j], t
            if kind == "split":
                fits = [i for i in range(max(t - 5, 1), min(t + 6, T)) if abs(gap[i, j] - math.log(a)) < 0.15]
                k = min(fits, key=lambda i: abs(i - t)) if fits else t
                off = abs(gap[k, j] - math.log(a))
                if off > 0.25 and off > abs(gap[k, j]):
                    notes.append((dates[t].date(), sym, f"ignored: a gap of {gap[t, j]:+.2f} does not fit x{a:.3f} ({text[:70]})"))
                    continue
                if (k, j, round(a, 3)) in done:  # listed twice
                    continue
                done.add((k, j, round(a, 3)))
                f[k, j] *= a
            elif kind == "rights" and 0 < b < pv and (t, j, "rights") not in done:
                done.add((t, j, "rights"))
                f[t, j] *= (pv + a * b) / ((1 + a) * pv)
            elif kind == "dividend" and a / pv < 0.5:
                f[t, j] *= 1 - a / pv
            elif kind == "demerger" and math.exp(gap[t, j]) / f[t, j] < 0.95:
                notes.append((dates[t].date(), sym, f"demerger or scheme: x{math.exp(gap[t, j]):.3f} from the opening gap ({text[:70]})"))
                f[t, j] = max(math.exp(gap[t, j]), 0.05)
    left = gap - np.log(f)
    n = np.arange(T, dtype=float)[:, None]
    before = pd.DataFrame(np.where(have, n, np.nan)).ffill().shift().to_numpy()
    for t, j in np.argwhere(have & (np.abs(left) > 0.35) & (n - before <= 10)):  # not a stock back from a long halt
        x = USUAL[np.argmin(np.abs(USUAL - left[t, j]))]
        if (symbols[j], str(dates[t].date())) in UNLISTED_SCHEMES:
            f[t, j] *= math.exp(left[t, j])
            notes.append((dates[t].date(), symbols[j], f"known demerger: x{math.exp(left[t, j]):.3f} from the opening gap; not in NSE's list"))
        elif abs(x - left[t, j]) < 0.08:
            f[t, j] *= math.exp(x)
            notes.append((dates[t].date(), symbols[j], f"inferred x{math.exp(x):.3f} from a gap of {left[t, j]:+.2f}; not in NSE's list"))
        else:
            notes.append((dates[t].date(), symbols[j], f"kept as a real move: opening gap {left[t, j]:+.2f}"))
    return pd.DataFrame(f, index=dates, columns=symbols)


def wide(long: pd.DataFrame, rename: dict[str, str] | None = None, exclude: set[str] | None = None) -> dict[str, pd.DataFrame]:
    """date x stock frames as quoted, renamed companies joined up."""
    rename = rename or {}
    code, names = pd.factorize(long["symbol"])
    names = [None if s in (exclude or ()) else rename.get(s, s) for s in names]
    symbols = sorted({s for s in names if s is not None})
    at = {s: j for j, s in enumerate(symbols)}
    sj = np.array([at.get(s, -1) for s in names])[code]
    dates = pd.DatetimeIndex(np.sort(long["date"].unique()))
    ti = np.searchsorted(dates.to_numpy(), long["date"].to_numpy())
    # the busiest line of a stock's day is written last, so it wins
    order = np.argsort(np.nan_to_num(long["value"].to_numpy(float)), kind="stable")
    order = order[sj[order] >= 0]
    out = {}
    for c in ("open", "high", "low", "close", "volume", "value", "delivery"):
        a = np.full((len(dates), len(symbols)), np.nan)
        a[ti[order], sj[order]] = long[c].to_numpy(float)[order]
        out[c] = pd.DataFrame(a, index=dates, columns=symbols)
    return out


def adjust(raw: dict[str, pd.DataFrame], actions: pd.DataFrame | None = None, notes: list | None = None) -> dict[str, pd.DataFrame]:
    """Total-return prices: open, high, low, close and volume adjusted, plus
    value (rupees traded), delivery (percent), `raw_close` and the `factor` of
    each day."""
    f = adjustment_factors(raw, actions, notes)
    # everything before an event is multiplied by its factor: cumulative product from the right
    adj = np.ones(f.shape)
    adj[:-1] = np.cumprod(f.to_numpy()[:0:-1], axis=0)[::-1]
    out = {c: raw[c] * adj for c in ("open", "high", "low", "close")}
    return {**out, "volume": raw["volume"] / adj, "value": raw["value"], "delivery": raw["delivery"], "raw_close": raw["close"], "factor": f}


def panels(long: pd.DataFrame, rename: dict[str, str] | None = None, exclude: set[str] | None = None,
           actions: pd.DataFrame | None = None, notes: list | None = None) -> dict[str, pd.DataFrame]:
    """`wide` and `adjust` in one step."""
    if actions is not None:
        actions = actions.assign(symbol=[(rename or {}).get(s, s) for s in actions["symbol"]])
    return adjust(wide(long, rename, exclude), actions, notes)


def history(arc: EquityArchive, start: date, n: int = 300, notes: list | None = None,
            keep: list[str] | tuple = ()) -> tuple[dict[str, pd.DataFrame], pd.DataFrame]:
    """Adjusted panels of every company that was ever among the n most traded
    (and of those in `keep`), and the point-in-time universe (see liquid_universe)."""
    rename, funds = companies(arc.isins(start))
    raw = wide(arc.long(start), rename, funds)
    u = liquid_universe({**raw, "raw_close": raw["close"]}, n)
    ever = list(u.columns[u.notna().any() | u.columns.isin(keep)])
    acts = arc.actions(start)
    acts = acts.assign(symbol=[rename.get(s, s) for s in acts["symbol"]])
    return adjust({k: v[ever] for k, v in raw.items()}, acts, notes), u[ever]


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
