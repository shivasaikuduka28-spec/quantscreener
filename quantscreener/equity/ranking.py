"""The ranking of Indian stocks, run live the way it was tested.

Two published ideas, averaged, with nothing fitted to the data:
* momentum: stocks that have risen for 6 to 12 months and trade above their
  200-day average;
* steady strength: high return for the risk taken, close to the 52-week high,
  low volatility, no lottery-like jumps.

research/strategy.py tests it on NSE's own files since 2012, companies that later
collapsed or were delisted included, and evidence.json holds what each part of
the list went on to do. Models fitted to the same signals did worse there, so
none is used.

Prices come from NSE's daily files when they can be had, so splits, demergers
and renamed companies are treated as in the test. Otherwise the app's own prices
are used and the source is named.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import factors as fx

log = logging.getLogger(__name__)

VERSION = "momentum + steady strength, December 2026"
STEADY = ("mom_risk", "mom_resid", "high_52w", "low_vol", "no_lottery")
MOMENTUM = ("mom_12_1", "mom_6_1", "trend_200")
SESSIONS = 760  # what the slowest signal looks back on: a year of averages, a year of betas, a year of residuals.
                # With 750 or more the ranking equals the tested one exactly; with 540 stocks move up to 13 places.
EVIDENCE_FILE = Path(__file__).with_name("evidence.json")

# What a place in the ranking is called. research/strategy.py measures what each
# of these groups went on to do, with these same lines and waits.
BUY, KEEP, WEAK = 0.90, 0.70, 0.30
FELL_SESSIONS = 10      # wait after a heavy fall the market doesn't explain (factors.surprises)
RESULTS_HOLD = 63       # sessions a results trade lasts
RESULTS_SESSIONS = 60   # wait until the next results after a set the market disliked
BIG_MOVE = 1.5          # a results move is big from 1.5 times the stock's usual size
GIANTS = 100            # among the 100 most traded companies the ranking had next to no edge
STALE = 3               # sessions a ranking may fall behind before nothing new is bought on it and the page says so
LABELS = ("Buy list", "Wait", "Hold", "Neutral", "Avoid")
UNRATED = "Not rated"
QUANTILES = (.05, .10, .25, .50, .75, .90, .95)  # of the moves in evidence.json
NORMAL = (-1.645, -1.282, -.674, 0.0, .674, 1.282, 1.645)


def label(rank: float | None, wait: bool = False) -> str:
    """`rank` is 0 (worst) to 1. Waiting only matters for stocks that would be bought."""
    if rank is None or not np.isfinite(rank):
        return UNRATED
    if rank > BUY:
        return "Wait" if wait else "Buy list"
    return "Hold" if rank > KEEP else "Neutral" if rank > WEAK else "Avoid"


def shown(rank: float) -> int:
    """A rank (0 to 100) as it is printed. Rounded down: 69.6 is under the 70 a stock must keep."""
    return int(rank)


def waiting(row: dict | None) -> str | None:
    """Why a stock that ranks high enough is not bought yet (None = nothing against it).
    `row` is one of `describe`'s."""
    fell, res = (row or {}).get("fell"), (row or {}).get("results")
    if fell:
        return (f"fell {abs(fell['pct']):.0f}% on {_day(fell['date'])} on heavy trading, far more than the market explains. "
                f"After falls like that stocks kept lagging for about two weeks")
    if res and res["move"] <= -BIG_MOVE and res["sessions_ago"] <= RESULTS_SESSIONS:
        return (f"the market took its last results badly (a move {abs(res['move']):.1f} times the usual size, known on {_day(res['known'])}). "
                f"Such stocks lagged for the next three months, so it waits for the next results")
    return None


def good_results(row: dict | None, within: int = 1) -> bool:
    """A results trade: a big move up on the results, in a stock from the top half,
    known at the close at most `within` - 1 sessions ago."""
    res = (row or {}).get("results")
    return bool(res and res["move"] >= BIG_MOVE and res["sessions_ago"] < within and (row.get("rank") or 0) > 50)


def _day(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%B}"


@lru_cache(maxsize=2)
def evidence(path: Path = EVIDENCE_FILE) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def odds(name: str | None, giant: bool = False, h: int = 21) -> dict | None:
    """What stocks with this label went on to do over h sessions (10, 21 or 63)
    in the tests, after costs: up_pct = how many of 100 made money, avg_pct,
    worst_tenth_pct, excess_pct = against the average stock, t = how sure that
    is. For the 100 most traded companies (`giant`) their own numbers."""
    ev = evidence()
    if name == "Good results":
        x = ((ev.get("results") or {}).get("up") or {}).get(str(h), {})
    else:
        x = ((ev.get("largest" if giant else "labels") or {}).get(str(h)) or {}).get(name) or {}
    a = x.get("all")
    if not a:
        return None
    late = x.get("2024-26") or {}
    # as measured: rounding here and again on the page would show 55.49 as 56
    return {"sessions": h, "cases": a["trades"], "up_pct": a["profitable %"], "avg_pct": a["avg net %"], "worst_tenth_pct": a["worst tenth %"],
            "best_tenth_pct": a["best tenth %"], "excess_pct": a["excess %"], "t": a["t"],
            "late_up_pct": late.get("profitable %"), "late_excess_pct": late.get("excess %")}


def moves(name: str | None, vol: float | None, h: int = 21) -> dict[float, float] | None:
    """{quantile: move in %} a stock with this daily volatility can make in h
    sessions, shaped like the moves of the stocks that had the same label."""
    if not vol or not np.isfinite(vol):
        return None
    ev = evidence()
    x = (ev.get("results") or {}).get("up") if name == "Good results" else ev.get("labels")
    x = ((x or {}).get(str(h)) or {})
    z = ((x if name == "Good results" else x.get(name) or {}).get("all") or {}).get("z") or NORMAL
    return {q: round(100 * float(np.expm1(k * vol * h ** .5)), 2) for q, k in zip(QUANTILES, z)}


# ---------------------------------------------------------------- the score
def pct_rank(a: np.ndarray) -> np.ndarray:
    """Share of the list at or under each value, along the last axis (NaN = not ranked)."""
    return pd.DataFrame(np.atleast_2d(a)).rank(axis=1, pct=True).to_numpy().reshape(np.shape(a))


def _mean(parts: list[np.ndarray], need: int) -> np.ndarray:
    x = np.stack(parts)
    n = np.isfinite(x).sum(axis=0)
    return np.where(n >= need, np.nansum(x, axis=0) / np.maximum(n, 1), np.nan)


def composite(F: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    """Ranks from 0 (worst) to 1 of the two halves and of their average. `F`
    holds each signal's ranks (factors.ranks) as date x stock arrays."""
    steady = pct_rank(_mean([np.asarray(F[k], float) for k in STEADY], 3))
    momentum = pct_rank(_mean([np.asarray(F[k], float) for k in MOMENTUM], 2))
    return {"steady": steady, "momentum": momentum, "rank": pct_rank((steady + momentum) / 2)}


# ---------------------------------------------------------------- live
def panels_of(prices: dict[str, pd.DataFrame], until: date) -> dict[str, pd.DataFrame]:
    """The app's own daily bars as date x stock frames, finished sessions only."""
    cols: dict[str, dict] = {c: {} for c in ("open", "high", "low", "close", "volume")}
    for s, df in prices.items():
        x = df[[ts.date() <= until for ts in df.index]].tail(SESSIONS)
        x = x.set_axis(pd.DatetimeIndex([ts.date() for ts in x.index]))
        x = x[~x.index.duplicated(keep="last")]
        for c in cols:
            cols[c][s] = x[c].astype(float)
    p = {c: pd.DataFrame(v).sort_index() for c, v in cols.items()}
    # a day only a few stocks have is a stray bar, not a session
    real = p["close"].notna().sum(axis=1) >= 0.3 * max(p["close"].shape[1], 1)
    p = {c: v[real] for c, v in p.items()}
    return {**p, "value": p["close"] * p["volume"], "raw_close": p["close"]}


def describe(p: dict[str, pd.DataFrame], u: pd.DataFrame | None, follow: list[str], days: pd.DataFrame | None = None) -> dict[str, dict]:
    """The ranking on the panels' last session, with what else the plans need to
    know about each stock in `follow`. Ranks are among `follow` and the tested
    universe `u` together."""
    f = fx.features(p, None, u)
    day = p["close"].index[-1]
    known = p["close"].notna().loc[day]
    inside = known & known.index.isin(follow)
    if u is not None:
        inside |= known & u.loc[day].notna()
    one = pd.DataFrame([inside.where(inside)], index=[day])
    S = pd.DataFrame({k: v[0] for k, v in composite({k: fx.ranks(f[k].loc[[day]], one) for k in STEADY + MOMENTUM}).items()}, index=known.index)
    S = S.dropna()
    x = fx.surprises(p, -f["low_beta"], u)
    fell = x["fell"].tail(10)
    vol, m12, high, trend = -f["low_vol"].loc[day], f["mom_12_1"].loc[day] + f["mom_1"].loc[day], f["high_52w"].loc[day], f["trend_200"].loc[day]
    r2 = fx.rsi(p["close"].ffill().tail(250)).iloc[-1]
    moves = fx.results_moves(x, days).tail(63) if days is not None and len(days) else None
    dates = p["close"].index
    traded = p["value"].tail(126).fillna(0.0).median().where(known).rank(ascending=False)
    num = lambda v, d: round(float(v), d) if np.isfinite(v) else None
    pct = lambda v: num(100 * np.expm1(v), 1)
    out = {}
    for s in S.index.intersection(follow):
        row = {**{k: round(100 * float(S.at[s, k]), 1) for k in ("rank", "momentum", "steady")}, "vol": num(vol[s], 5), "rsi2": num(r2[s], 1), "traded": int(traded[s]),
               "year_pct": pct(m12[s]), "from_high_pct": pct(high[s]), "above_200d_pct": pct(trend[s])}
        if fell[s].any():
            d = fell.index[fell[s].to_numpy(bool)][-1]
            row["fell"] = {"date": d.date().isoformat(), "pct": round(100 * float(np.expm1(np.log(p["close"][s].ffill()).diff()[d])), 1)}
        if moves is not None and moves[s].notna().any():
            d = moves[s].last_valid_index()
            row["results"] = {"known": d.date().isoformat(), "move": round(float(moves.at[d, s]), 2), "sessions_ago": int(len(dates) - 1 - dates.get_loc(d))}
        out[s] = row
    return out


def behind(cal, as_of: str, last: date) -> int:
    """How many finished sessions a ranking hasn't seen, `last` being the latest."""
    n = 0
    while last.isoformat() > as_of and n < 99:
        last, n = cal.previous_trading_day(last), n + 1
    return n


class Ranker:
    """The ranking after the latest finished session: worked out once a session,
    kept in the store, and served from there until the next one."""

    RETRY = 1200  # seconds between looks for a file NSE hasn't published yet
    NSE_BY = 5.5  # hours after the close by which NSE's file is out; later the app's own prices will do

    def __init__(self, store, m, folder: str | Path | None = None):
        """`folder` keeps NSE's daily files; without one the app's own prices are used."""
        self.store, self.m = store, m
        self.dir = Path(folder) if folder else None
        self._tried = 0.0

    def last(self) -> dict | None:
        return self.store.get(f"ranking:{self.m.id}")

    def session(self, now: datetime) -> date:
        """The latest session that has closed."""
        cal, d = self.m.cal, now.date()
        if cal.is_trading_day(d) and now >= cal.session_close(d) + timedelta(minutes=20):
            return d
        return cal.previous_trading_day(d)

    def behind(self, now: datetime) -> int | None:
        have = self.last()
        return behind(self.m.cal, have["as_of"], self.session(now)) if have else None

    def refresh(self, prices: dict[str, pd.DataFrame], now: datetime) -> dict | None:
        want, have = self.session(now), self.last()
        if have and have.get("version") != VERSION:
            have = None  # made by an earlier rule
        if not prices or (have and have["as_of"] >= want.isoformat()):
            return have
        if time.time() - self._tried < self.RETRY and have:
            return have
        self._tried = time.time()
        rec = self._nse(list(prices), want)
        late = now >= self.m.cal.session_close(want) + timedelta(hours=self.NSE_BY)
        behind = rec is None or rec["as_of"] < want.isoformat()
        if (behind and late) or (rec is None and have is None):
            own = self._own(prices, want)
            rec = own if own and (rec is None or own["as_of"] > rec["as_of"]) else rec
        if rec is None or (have and rec["as_of"] < have["as_of"]):
            return have
        self.store.put(f"ranking:{self.m.id}", rec)
        return rec

    def _record(self, p, u, follow, days, source) -> dict:
        rows = describe(p, u, follow, days)
        return {"as_of": p["close"].index[-1].date().isoformat(), "made_at": self.m.cal.now().isoformat(timespec="minutes"), "source": source,
                "version": VERSION, "n": len(rows), "rows": rows}

    def _nse(self, follow: list[str], want: date) -> dict | None:
        """From NSE's own files, exactly as in the test; None when they can't be had."""
        if self.dir is None:
            return None
        from ..data import nse_equity as ne
        try:
            start = want - timedelta(days=int(SESSIONS * 1.5))
            arc = ne.EquityArchive(self.dir)
            arc.update(start, want)
            p, u = ne.history(arc, start, 300, keep=follow)
            if len(p["close"]) < 700:
                log.warning("NSE archive: only %d sessions, so the app's own prices are used", len(p["close"]))
                return None
            return self._record(p, u, follow, arc.results_days(want - timedelta(days=100)), "NSE's daily files")
        except Exception as e:
            log.warning("ranking from NSE's files failed: %s", e)
            return None

    def official(self, days: list[date]) -> dict[date, pd.DataFrame]:
        """NSE's own prices of these days, as traded, where the ranking has downloaded them."""
        if self.dir is None:
            return {}
        from ..data.nse_equity import EquityArchive
        return EquityArchive(self.dir).cached(days)

    def _own(self, prices: dict[str, pd.DataFrame], want: date) -> dict | None:
        try:
            p = panels_of(prices, want)
            return self._record(p, None, list(prices), None, "the app's own prices") if len(p["close"]) >= 300 else None
        except Exception as e:
            log.warning("ranking from own prices failed: %s", e)
            return None
