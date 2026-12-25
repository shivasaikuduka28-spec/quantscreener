"""Benchmarks: other forecasts of the same index closes, logged next to ours
and scored on the same targets once the closes are known.

Sources, per index and target close:

* ours: the app's own model. Nifty 50 and the S&P 500 use the full index
  forecaster; the other indices use the stock-page model (price history and
  the volatility index only).
* options: the range the options market prices. Nifty and Bank Nifty use the
  at-the-money implied volatility of their nearest expiry (NSE live chain, or
  the last NSE closing prices). Sensex uses India VIX, which is Nifty's 30-day
  implied volatility. The S&P 500 uses Cboe's 1-day VIX (VIX1D) for the next
  close and VIX beyond. The Nasdaq 100 uses VXN.
* kalshi: the crowd's probabilities from Kalshi's regulated daily markets on
  where the S&P 500 and Nasdaq-100 close (US only, next close only).
* random_walk: no view at all. The median is today's level; the width comes
  from recent realised volatility.

Option and volatility-index ranges are risk-neutral. They usually run a little
wide (investors pay up for protection) and hold no view on direction, so they
get no probability of rising and are scored on their ranges only.

Scoring uses only targets every compared source forecast within the same
hour, so no source gains by picking easy days. The scores are coverage of the
50% and 90% ranges, the quantile (pinball) loss and, where a source states
one, the Brier score of its probability of finishing higher.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta

import httpx
import numpy as np
import pandas as pd
from scipy.stats import norm

log = logging.getLogger(__name__)

QS = (0.05, 0.25, 0.5, 0.75, 0.95)
QK = ("q05", "q25", "q50", "q75", "q95")
SOURCES = {
    "ours": "QuantScreener",
    "options": "Options market",
    "kalshi": "Kalshi crowd",
    "random_walk": "Random walk",
}

# (name, Yahoo symbol, NSE option symbol, volatility index for the options column, Kalshi series)
INDICES = {
    "IN": [("Nifty 50", "^NSEI", "NIFTY", "^INDIAVIX", None),
           ("Bank Nifty", "^NSEBANK", "BANKNIFTY", "^INDIAVIX", None),
           ("Sensex", "^BSESN", None, "^INDIAVIX", None)],
    "US": [("S&P 500", "^GSPC", None, "^VIX", "KXINX"),
           ("Nasdaq 100", "^NDX", None, "^VXN", "KXNASDAQ100")],
}
KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"


# ---------------------------------------------------------------- distributions
def lognormal(spot: float, sigma: float, median: float | None = None) -> dict:
    m = median or spot
    return {k: float(m * math.exp(norm.ppf(q) * sigma)) for k, q in zip(QK, QS)}


def sessions_until(cal, now: datetime, target: date) -> float:
    """Trading sessions of variance between now and the target date's close:
    what's left of today's session (all of it before the open), plus every
    full session after today up to the target."""
    today = now.date()
    full = sum(1 for d in cal.next_trading_days(today, 40) if d <= target)
    part = 0.0
    if cal.is_trading_day(today) and target >= today:
        close = cal.session_close(today)
        if now < close:
            opens = close - timedelta(minutes=cal.session_minutes)
            part = 1.0 if now <= opens else (close - now).total_seconds() / (cal.session_minutes * 60)
    return max(full + part, 0.05)


def ewma_vol(close: pd.Series, lam: float = 0.94) -> float | None:
    r = np.log(close.astype(float)).diff().dropna().tail(250)
    if len(r) < 30:
        return None
    w = lam ** np.arange(len(r))[::-1]
    return float(np.sqrt((w * r.values ** 2).sum() / w.sum()))


def atm_iv_from_chain(chain: dict | None) -> float | None:
    """At-the-money implied volatility (annual, as a fraction) from a live
    chain, averaging the call and put IVs of the two strikes nearest spot."""
    if not chain or not chain.get("rows") or not chain.get("spot"):
        return None
    rows = sorted(chain["rows"], key=lambda r: abs(r["strike"] - chain["spot"]))[:2]
    ivs = [r[k] for r in rows for k in ("ce_iv", "pe_iv") if r.get(k) and 1 < r[k] < 150]
    return float(np.mean(ivs)) / 100 if ivs else None


# ---------------------------------------------------------------- Kalshi
_MON = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def kalshi_event_date(ticker: str) -> date | None:
    """KXINX-26DEC08H1600 -> 2026-12-08 (closing-time events only)."""
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})(?:H(\d{4}))?", ticker or "")
    if not m or m.group(2) not in _MON or (m.group(4) and m.group(4) != "1600"):
        return None
    return date(2000 + int(m.group(1)), _MON[m.group(2)], int(m.group(3)))


def _price(mk: dict, side: str) -> float | None:
    """A market's price in dollars (0-1); Kalshi has sent both cents and dollars."""
    v = mk.get(f"{side}_dollars")
    if v not in (None, ""):
        try:
            return float(v)
        except (TypeError, ValueError):
            pass
    v = mk.get(side)
    return None if v in (None, "") else float(v) / 100


def kalshi_distribution(markets: list[dict], spot: float) -> dict | None:
    """Quantiles and P(close > spot) from one event's range buckets: each
    bucket's probability is its bid/ask midpoint (last trade if the quote is
    empty or wide), normalised to sum to one; the CDF is linear inside a
    bucket, and the open-ended tails are one bucket wide."""
    buckets = []
    for mk in markets:
        st = str(mk.get("strike_type", "")).lower()
        lo, hi = mk.get("floor_strike"), mk.get("cap_strike")
        bid, ask, last = _price(mk, "yes_bid"), _price(mk, "yes_ask"), _price(mk, "last_price")
        p = (bid + ask) / 2 if bid and ask and ask - bid <= 0.2 else last
        if p is None:
            continue
        if st == "between" and lo is not None and hi is not None:
            buckets.append([float(lo), float(hi), p])
        elif st.startswith("less") and hi is not None:
            buckets.append([None, float(hi), p])
        elif st.startswith("greater") and lo is not None:
            buckets.append([float(lo), None, p])
    inner = [b for b in buckets if b[0] is not None and b[1] is not None]
    if len(inner) < 4:
        return None
    width = float(np.median([b[1] - b[0] for b in inner]))
    for b in buckets:
        if b[0] is None:
            b[0] = b[1] - width
        if b[1] is None:
            b[1] = b[0] + width
    buckets.sort(key=lambda b: b[0])
    tot = sum(b[2] for b in buckets)
    if not 0.6 <= tot <= 1.6:
        return None  # stale or one-sided book: not a usable distribution
    xs, cdf = [buckets[0][0]], [0.0]
    for lo, hi, p in buckets:
        if lo > xs[-1]:
            xs.append(lo), cdf.append(cdf[-1])
        xs.append(hi), cdf.append(cdf[-1] + p / tot)
    xs, cdf = np.array(xs), np.minimum(np.array(cdf), 1.0)
    q = {k: float(np.interp(qq, cdf, xs)) for k, qq in zip(QK, QS)}
    p_up = float(1 - np.interp(spot, xs, cdf))
    return {**q, "p_up": p_up, "buckets": len(buckets), "book_total": round(tot, 3)}


class Kalshi:
    """Public market data, no account needed."""

    def __init__(self, base: str = KALSHI_API, client: httpx.Client | None = None):
        self.base = base.rstrip("/")
        self._client = client
        self.last_error: str | None = None
        self._cache: dict[str, tuple[float, list]] = {}

    def events(self, series: str) -> list[dict]:
        import time
        hit = self._cache.get(series)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
        try:
            c = self._client or httpx.Client(timeout=15, headers={"Accept": "application/json"})
            self._client = c
            r = c.get(f"{self.base}/events", params={"series_ticker": series, "status": "open",
                                                    "with_nested_markets": "true", "limit": 50})
            r.raise_for_status()
            ev = r.json().get("events") or []
            self.last_error = None
        except Exception as e:
            self.last_error = f"{type(e).__name__}: {e}"[:200]
            log.info("Kalshi %s failed: %s", series, e)
            ev = []
        self._cache[series] = (time.time(), ev)
        return ev

    def forecast(self, series: str, target: date, spot: float) -> dict | None:
        for ev in self.events(series):
            if kalshi_event_date(ev.get("event_ticker", "")) == target:
                d = kalshi_distribution(ev.get("markets") or [], spot)
                if d:
                    d["note"] = f"{d['buckets']} range markets, event {ev.get('event_ticker')}"
                return d
        return None


# ---------------------------------------------------------------- scoring
def pinball(row: dict, y: float) -> float:
    """Mean quantile loss over the five quantiles, as % of the starting level."""
    loss = 0.0
    for k, q in zip(QK, QS):
        e = y - row[k]
        loss += max(q * e, (q - 1) * e)
    return 100 * loss / len(QK) / row["spot"]


def scorecard(rows: list[dict], cal=None) -> list[dict]:
    """Score every source against ours on the targets both forecast within the
    same hour. `rows` are scored predictions (store rows with `source`).
    Leads are grouped into the next close (0-1 sessions) and later (2-5)."""
    groups: dict[tuple, dict[str, dict]] = {}
    for r in rows:
        src = r.get("source") or "ours"
        if r.get("horizon") != "daily" or r.get("realised") is None:
            continue
        made = datetime.fromisoformat(r["made_at"])
        tgt = datetime.fromisoformat(r["target"]).date()
        lead = (sum(1 for d in cal.next_trading_days(made.date(), 10) if d < tgt) if cal is not None
                else np.busday_count(made.date(), tgt))
        key = (r["symbol"], r["target"][:10], r["made_at"][:13])  # the desk and this module write targets differently
        groups.setdefault(key, {})[src] = {**r, "lead": "next close" if lead <= 0 else "2-5 sessions"}
    out = {}
    for (sym, _, _), by in groups.items():
        if "ours" not in by:
            continue
        o = by["ours"]
        for src, r in by.items():
            g = out.setdefault((sym, o["lead"], src), {"symbol": sym, "lead": o["lead"], "source": src, "n": 0,
                                                       "in50": 0, "in90": 0, "pin": 0.0, "pin_ours": 0.0, "closes": set(),
                                                       "abs_err": 0.0, "brier": 0.0, "brier_ours": 0.0, "nb": 0})
            y = r["realised"]
            g["n"] += 1
            g["closes"].add(r["target"][:10])
            g["in50"] += int(r["q25"] <= y <= r["q75"])
            g["in90"] += int(r["q05"] <= y <= r["q95"])
            g["pin"] += pinball(r, y)
            g["pin_ours"] += pinball(o, y)
            g["abs_err"] += 100 * abs(y / r["q50"] - 1)
            if r.get("p_up") is not None and o.get("p_up") is not None:
                up = float(y > r["spot"])
                g["brier"] += (r["p_up"] - up) ** 2
                g["brier_ours"] += (o["p_up"] - up) ** 2
                g["nb"] += 1
    res = []
    for g in out.values():
        n, nb = g["n"], g["nb"]
        res.append({
            "symbol": g["symbol"], "lead": g["lead"], "source": g["source"], "n": n, "closes": len(g["closes"]),
            "band50_coverage": g["in50"] / n, "band90_coverage": g["in90"] / n,
            "pinball_pct": g["pin"] / n, "median_abs_error_pct": g["abs_err"] / n,
            # > 0: our quantile loss is lower than this source's on the same targets
            "ours_better_by": (1 - g["pin_ours"] / g["pin"]) if g["source"] != "ours" and g["pin"] > 0 else None,
            "brier": g["brier"] / nb if nb else None,
            "brier_ours": g["brier_ours"] / nb if nb else None, "n_brier": nb,
        })
    return sorted(res, key=lambda x: (x["symbol"], x["lead"], list(SOURCES).index(x["source"])
                                      if x["source"] in SOURCES else 9))


# ---------------------------------------------------------------- per-market service
class IndexBenchmarks:
    """Builds the comparison for one market's indices and logs every source."""

    def __init__(self, desk, kalshi: Kalshi | None = None):
        self.d = desk
        self.kalshi = kalshi or Kalshi()
        self._ours: dict[str, tuple[float, dict]] = {}  # secondary indices: model output, refit hourly
        self.last: dict | None = None

    def specs(self):
        return INDICES.get(self.d.m.id, [])

    def symbols(self) -> list[str]:
        return [s[1] for s in self.specs()]

    def _ours_secondary(self, sym: str, hist: pd.DataFrame, vix: pd.Series) -> dict:
        import time
        from .compute import COMPUTE
        hit = self._ours.get(sym)
        if hit and time.time() - hit[0] < 3600 and hit[1].get("asof") == str(hist.index[-1].date()):
            return hit[1]
        fc = COMPUTE.run(self.d._stock_forecast, hist, vix, 0.0, priority=self.d.priority)
        out = {"asof": str(hist.index[-1].date()), "fc": fc}
        self._ours[sym] = (time.time(), out)
        return out

    def _implied_vol(self, nse_sym: str | None, vix_sym: str, lead_sessions: float, eod_iv: dict) -> tuple[float | None, str]:
        """Annual implied vol for this horizon and where it came from."""
        m = self.d.m
        if nse_sym:
            iv = atm_iv_from_chain(self.d.p.option_chain(nse_sym))
            if iv:
                return iv, f"{nse_sym} at-the-money IV, nearest expiry (NSE live)"
            if eod_iv.get(nse_sym):
                return eod_iv[nse_sym]["iv"], f"{nse_sym} at-the-money IV at NSE's {eod_iv[nse_sym]['date']} close"
        if m.id == "US" and vix_sym == "^VIX" and lead_sessions <= 1.05:
            v = self._last_close("^VIX1D")
            if v:
                return v / 100, "Cboe 1-day VIX (VIX1D)"
        v = self._last_close(vix_sym)
        if v:
            name = {"^INDIAVIX": "India VIX (Nifty 30-day implied vol)", "^VIX": "Cboe VIX (30-day)",
                    "^VXN": "Cboe VXN (Nasdaq-100 30-day)"}.get(vix_sym, vix_sym)
            return v / 100, name
        return None, ""

    def _last_close(self, sym: str) -> float | None:
        try:
            h = self.d.p.history(sym, "1d", "1mo")
            return float(h["close"].dropna().iloc[-1]) if len(h) else None
        except Exception:
            return None

    def build(self, fc: dict | None, eod_iv: dict | None = None) -> dict:
        from .data.base import to_tz
        d, cal, m = self.d, self.d.cal, self.d.m
        now = cal.now()
        eod_iv = eod_iv or {}
        out = []
        for name, ysym, nse_sym, vix_sym, series in self.specs():
            try:
                hist = to_tz(d.p.history(ysym, "1d", "5y"), cal.tz)
                if hist.empty or len(hist) < 300:
                    out.append({"name": name, "symbol": ysym, "error": "no price history"})
                    continue
                if ysym == m.index_symbol and fc and (fc.get("daily") or {}).get("path"):
                    spot = float(fc.get("spot") or hist["close"].iloc[-1])
                    path = fc["daily"]["path"]
                    ours = [(datetime.fromtimestamp(p["t"], cal.tz).date(), {k: p[k] for k in QK}, p["p_up"])
                            for p in (path[0], path[min(4, len(path) - 1)])]
                    basis = f"{m.index_name} forecaster (intraday, cues, news)"
                else:
                    vix = to_tz(d.p.history(vix_sym, "1d", "5y"), cal.tz)["close"]
                    o = self._ours_secondary(ysym, hist, vix)
                    spot = float(hist["close"].iloc[-1])
                    days = cal.next_trading_days(hist.index[-1].date(), 5)
                    ours = [(days[h - 1], {k: o["fc"][str(h)][k] for k in QK}, o["fc"][str(h)]["p_up"])
                            for h in (1, 5) if str(h) in o["fc"]]
                    basis = "stock-page model (price and volatility index only)"
                rv = ewma_vol(hist["close"])
                targets = []
                for tgt, q, pu in ours:
                    lead = sessions_until(cal, now, tgt)
                    src = {"ours": {**q, "p_up": pu, "note": basis}}
                    iv, iv_note = self._implied_vol(nse_sym, vix_sym, lead, eod_iv)
                    if iv:
                        src["options"] = {**lognormal(spot, iv * math.sqrt(lead / m.days_per_year)), "p_up": None,
                                          "note": iv_note, "iv": iv}
                    if series and lead <= 1.05 and d.p.name != "synthetic":
                        k = self.kalshi.forecast(series, tgt, spot)
                        if k:
                            src["kalshi"] = k
                    if rv:
                        src["random_walk"] = {**lognormal(spot, rv * math.sqrt(lead)), "p_up": None,
                                              "note": f"recent realised volatility {100 * rv * math.sqrt(m.days_per_year):.1f}% a year"}
                    targets.append({"target": tgt.isoformat(), "sessions": round(lead, 2), "sources": src})
                    self._log(ysym, tgt, spot, src, now)
                out.append({"name": name, "symbol": ysym, "spot": spot, "targets": targets})
            except Exception as e:
                log.info("benchmark %s failed: %s", name, e)
                out.append({"name": name, "symbol": ysym, "error": str(e)[:200]})
        self.last = {"market": m.id, "generated_at": now.isoformat(), "indices": out, "sources": SOURCES,
                     "kalshi_error": self.kalshi.last_error if m.id == "US" else None}
        return self.last

    def _log(self, sym: str, tgt: date, spot: float, src: dict, now: datetime):
        """Log the secondary indices' own forecasts and every other source. The
        main index's forecasts are already logged by the desk."""
        target = self.d.cal.session_close(tgt).isoformat()
        for s, q in src.items():
            if s == "ours" and sym == self.d.m.index_symbol:
                continue
            self.d.store.log_prediction(now.isoformat(), target, sym, "daily", spot, q, q.get("p_up"),
                                        source=None if s == "ours" else s)

    def report(self) -> dict:
        syms = [s[1] for s in self.specs()]
        rows = [r for s in syms for r in self.d.store.scored_predictions(s)]
        return {"live": self.last, "scorecard": scorecard(rows, self.d.cal), "sources": SOURCES}


# ---------------------------------------------------------------- stocks
STREET_LABELS = ((1.5, "Strong buy"), (2.5, "Buy"), (3.5, "Hold"), (4.5, "Sell"), (9, "Strong sell"))


def street_label(mean: float | None) -> str | None:
    if mean is None or not math.isfinite(mean):
        return None
    return next(lbl for cut, lbl in STREET_LABELS if mean <= cut)


def equity_snapshot(rows: list[dict]) -> dict:
    """What each source said about each stock today, for scoring in 10 sessions."""
    keep = ("price", "street_upside_pct", "upside_pct", "low_10d", "high_10d", "opt_low_10d", "opt_high_10d", "signal", "giant")
    # `rank`: the tested ranking's; the US list has only an untested order, kept apart
    return {r["symbol"]: {**{k: r.get(k) for k in keep}, ("rank" if r.get("signal") not in (None, "Not rated") else "order"): r.get("score")}
            for r in rows if r.get("price")}


def label_scorecard(snapshots: dict[str, dict], prices: dict[str, pd.DataFrame], hs: tuple = (21, 63), cost_pct: float = 0.25) -> dict:
    """What each label went on to do since it went live, measured as in the study
    (from the next open to the close h sessions after the signal, after costs)
    and next to what the study found. Every day's labels count, so stretches
    overlap: `days` says how many there are, not how many independent tests."""
    from .equity import ranking as rk
    out = {}
    opens, closes = ({s: x[k].set_axis([ts.date() for ts in x.index]) for s, x in prices.items()} for k in ("open", "close"))
    for h in hs:
        got: dict[str, list] = {}
        days = 0
        for day, snap in sorted(snapshots.items()):
            d, rets = date.fromisoformat(day), {}
            for sym, v in snap.items():
                o, c = opens.get(sym), closes.get(sym)
                if o is None or not v.get("signal") or "rank" not in v:
                    continue
                after = c[c.index >= d]  # the label was known before this session opened
                if len(after) >= h and d in o.index and o[d] > 0:
                    rets[sym] = 100 * (float(after.iloc[h - 1]) / float(o[d]) - 1) - cost_pct
            if len(rets) < 50:
                continue
            days += 1
            avg = sum(rets.values()) / len(rets)
            for sym, r in rets.items():
                got.setdefault(snap[sym]["signal"], []).append((r, r - avg))
        if days:
            tested = lambda n: rk.odds(n, False, h) or {}
            out[str(h)] = {"days": days, "labels": {n: {"n": len(x), "up_pct": round(100 * sum(r > 0 for r, _ in x) / len(x), 1), "avg_pct": round(sum(r for r, _ in x) / len(x), 2),
                                                        "excess_pct": round(sum(e for _, e in x) / len(x), 2), "tested_up_pct": tested(n).get("up_pct"), "tested_excess_pct": tested(n).get("excess_pct")}
                                                    for n in rk.LABELS if (x := got.get(n))}}
    return out


def _spearman(a: pd.Series, b: pd.Series) -> float | None:
    j = pd.concat([a, b], axis=1).dropna()
    if len(j) < 8:
        return None
    return float(j.iloc[:, 0].rank().corr(j.iloc[:, 1].rank()))


def equity_scorecard(snapshots: dict[str, dict], prices: dict[str, pd.DataFrame], h: int = 10) -> dict:
    """Score daily snapshots that are at least `h` sessions old.

    Ranking: the Spearman correlation (IC) between each source's view and the
    stock's return over the next `h` sessions, for our ranking, the Street's
    consensus upside, our fair-value upside, and the 10-day model the ranking
    replaced on 28 December 2026 (`before`). Daily snapshots overlap, so the
    t-statistic counts one independent window per `h` days.
    Ranges: how often the 10-session close landed inside our 90% range and
    the options market's, and their average widths."""
    ics = {"ours": [], "street": [], "fair_value": [], "before": []}
    rng = {"ours": [0, 0, 0.0], "options": [0, 0, 0.0]}
    used = 0
    for day, snap in sorted(snapshots.items()):
        rets, cols = {}, {k: {} for k in ics}
        for sym, v in snap.items():
            df = prices.get(sym)
            if df is None or not v.get("price"):
                continue
            after = df["close"][df.index.date > date.fromisoformat(day)]
            if len(after) < h:
                continue
            y = float(after.iloc[h - 1])
            rets[sym] = y / v["price"] - 1
            cols["ours"][sym] = v.get("rank", v.get("order"))
            cols["before"][sym] = v.get("pred_ret_10d")
            cols["street"][sym] = v.get("street_upside_pct")
            cols["fair_value"][sym] = v.get("upside_pct")
            for src, lo, hi in (("ours", "low_10d", "high_10d"), ("options", "opt_low_10d", "opt_high_10d")):
                if v.get(lo) and v.get(hi):
                    rng[src][0] += 1
                    rng[src][1] += int(v[lo] <= y <= v[hi])
                    rng[src][2] += 100 * (v[hi] - v[lo]) / v["price"]
        if len(rets) < 8:
            continue
        used += 1
        r = pd.Series(rets, dtype=float)
        for src in ics:
            ic = _spearman(pd.Series(cols[src], dtype=float), r)
            if ic is not None:
                ics[src].append(ic)
    out = {"snapshots_scored": used, "horizon_sessions": h, "ranking": {}, "ranges": {}}
    for src, v in ics.items():
        if v:
            n_ind = len(v) / h  # consecutive days share all but one of their sessions
            sd = float(np.std(v, ddof=1)) if n_ind >= 3 else None  # before that their spread says nothing
            out["ranking"][src] = {"mean_ic": float(np.mean(v)), "n": len(v),
                                   "t_stat": float(np.mean(v) / sd * math.sqrt(n_ind)) if sd else None}
    for src, (n, hit, w) in rng.items():
        if n:
            out["ranges"][src] = {"n": n, "coverage90": hit / n, "avg_width_pct": w / n}
    return out
