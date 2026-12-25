"""Price shocks and news-aware fair-value reviews.

The screener's base fair value is built from slow inputs: reported and forward
EPS, sector P/E, and the analysts' consensus target. None of these move on the
day a stock gaps on news (export curbs, a lost contract, a fraud probe), so on
its own the fair value lags reality.

This module does two things:

1. ``detect_shocks``: finds stocks whose recent move is large *relative to
   their own market-adjusted volatility* (a residual z-score), so a 4% drop in
   a quiet utility counts and a 4% day in a volatile chip stock doesn't.
2. ``ValuationReviewer``: for shocked stocks (and the screener's top picks),
   asks the LLM to investigate the cause with live news and classify it as
   structural, temporary or noise, with an estimated effect on intrinsic value
   and whether the analyst consensus predates the news. Reviews are cached in
   the store and redone when a new shock appears or they go stale.

Without an LLM the screener still reacts: an unexplained shock drops the
(probably stale) analyst leg from the fair value and blocks buy signals until
someone looks.
"""
from __future__ import annotations

import hashlib
import logging
import math
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

CLASSES = ("structural", "temporary", "noise", "unclear")
REVIEW_TTL = timedelta(hours=24)
SHOCK_Z1, SHOCK_Z5 = 3.5, 3.5
MIN_EXCESS = 0.05  # and still at least 5% away from where the market alone would have taken it


def detect_shocks(prices: dict[str, pd.DataFrame], mkt: pd.Series, window: int = 20,
                  est: int = 250) -> dict[str, dict]:
    """Return {symbol: shock} for stocks with a large market-adjusted move in
    the last ``window`` sessions. Beta and residual volatility are estimated
    on the ``est`` sessions before that window, so the shock itself doesn't
    inflate the yardstick it's measured with."""
    rm = np.log(mkt.astype(float)).diff()
    out = {}
    for sym, df in prices.items():
        c = df["close"].astype(float)
        r = np.log(c).diff()
        j = pd.concat([r.rename("s"), rm.rename("m")], axis=1, join="inner").dropna()
        if len(j) < window + 60:
            continue
        hist, recent = j.iloc[-(window + est):-window], j.iloc[-window:]
        var_m = hist["m"].var()
        beta = float(hist["s"].cov(hist["m"]) / var_m) if var_m > 0 else 1.0
        beta = float(np.clip(beta, 0.2, 2.5))
        sig = float((hist["s"] - beta * hist["m"]).std())
        if not sig or not math.isfinite(sig):
            continue
        res = recent["s"] - beta * recent["m"]
        z1 = res / sig
        z5 = res.rolling(5, min_periods=1).sum() / (sig * np.sqrt(res.rolling(5, min_periods=1).count()))
        worst = min(z1.min(), z5.min())
        best = max(z1.max(), z5.max())
        hit_dn = z1.min() <= -SHOCK_Z1 or z5.min() <= -SHOCK_Z5
        hit_up = z1.max() >= SHOCK_Z1 or z5.max() >= SHOCK_Z5
        if not (hit_dn or hit_up):
            continue
        kind = "drop" if hit_dn and (not hit_up or -worst >= best) else "jump"
        if kind == "drop":
            z = z1 if z1.min() <= z5.min() else z5
        else:
            z = z1 if z1.max() >= z5.max() else z5
        when = z.idxmin() if kind == "drop" else z.idxmax()
        # move measured from the close before the shock window opened to now
        pos = c.index.get_loc(when)
        start = max(0, pos - (5 if z is z5 else 1))
        base = float(c.iloc[start])
        last = float(c.iloc[-1])
        m_move = float(mkt.reindex(c.index).ffill().iloc[-1] / mkt.reindex(c.index).ffill().iloc[start] - 1)
        excess = last / base - 1 - beta * m_move
        if abs(excess) < MIN_EXCESS or (kind == "drop") != (excess < 0):
            continue  # small, or already retraced
        out[sym] = {
            "kind": kind,
            "date": pd.Timestamp(when).date().isoformat(),
            "sessions_ago": int(len(c) - 1 - pos),
            "z": round(float(z.loc[when]), 2),
            "move_pct": round(100 * (last / base - 1), 2),
            "market_move_pct": round(100 * m_move, 2),
            "excess_pct": round(100 * excess, 2),
            "beta": round(beta, 2),
            "daily_resid_vol_pct": round(100 * sig, 2),
        }
    return out


def _shock_sig(shock: dict | None) -> str:
    return f"{shock['kind']}:{shock['date']}" if shock else "none"


def _clip(x, lo, hi, default=0.0):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return default
    return default if not math.isfinite(x) else float(np.clip(x, lo, hi))


def clean_review(raw: dict) -> dict:
    """Coerce an LLM answer into the review schema, with safe bounds."""
    cls = str(raw.get("classification", "unclear")).lower().strip()
    cls = next((c for c in CLASSES if cls.startswith(c)), "unclear")
    ev = []
    for e in (raw.get("evidence") or [])[:6]:
        if isinstance(e, dict):
            ev.append({"claim": str(e.get("claim", ""))[:300], "source": str(e.get("source", ""))[:200],
                       "date": str(e.get("date", ""))[:20]})
        elif isinstance(e, str):
            ev.append({"claim": e[:300], "source": "", "date": ""})
    return {
        "cause": str(raw.get("cause", ""))[:400],
        "classification": cls,
        "intrinsic_value_impact_pct": _clip(raw.get("intrinsic_value_impact_pct"), -60, 60),
        "confidence": _clip(raw.get("confidence"), 0, 1, 0.3),
        "analyst_target_stale": bool(raw.get("analyst_target_stale", False)),
        "horizon": str(raw.get("horizon", ""))[:80],
        "summary": str(raw.get("summary", ""))[:600],
        "evidence": ev,
        "watch": [str(w)[:160] for w in (raw.get("watch") or [])[:4]],
    }


SYSTEM = (
    "You are a sell-side equity analyst doing a same-day valuation check. Investigate what is driving this stock "
    "right now using current news (search the web and X if you can; otherwise rely on the headlines given and say "
    "so). Decide whether the driver changes the company's intrinsic value: STRUCTURAL = lasting change to future "
    "cash flows (lost market, regulation, export restrictions, broken business model, fraud, permanent margin "
    "change); TEMPORARY = real but transient hit or boost (one quarter's disruption, a strike, an inventory cycle, a "
    "sector-wide sell-off, a short-lived tariff); NOISE = no company-specific news, flows or sentiment only; UNCLEAR "
    "= you can't tell. Estimate the percent change in intrinsic value per share (negative for damage) from the "
    "evidence, not from the price move: a stock can fall 15% on news worth 3% of value, or 3% on news worth 15%. "
    "Say whether the analysts' consensus target likely predates the news. Do not invent facts; if you found nothing, "
    "say so and use NOISE or UNCLEAR with low confidence. Reply with one JSON object only, keys: cause (string), "
    "classification (structural|temporary|noise|unclear), intrinsic_value_impact_pct (number, -60..60), confidence "
    "(0..1), analyst_target_stale (bool), horizon (string, how long the effect lasts), summary (2-3 sentences), "
    "evidence (list of {claim, source, date}), watch (list of what would change the view)."
)


class ValuationReviewer:
    def __init__(self, llm, store, news, market, settings):
        self.llm, self.store, self.news, self.m, self.s = llm, store, news, market, settings

    def key(self, sym: str) -> str:
        return f"valreview:{self.m.id}:{sym}"

    def cached(self, symbols, now: datetime | None = None, max_age: timedelta = timedelta(days=7)) -> dict[str, dict]:
        """Stored reviews still young enough to apply (a week; they are redone
        sooner whenever the shock or the headlines change)."""
        out = {}
        for s in symbols:
            r = self.store.get(self.key(s))
            if not r:
                continue
            try:
                if now is not None and now - datetime.fromisoformat(r["generated_at"]) > max_age:
                    continue
            except (KeyError, ValueError, TypeError):
                continue
            out[s] = r
        return out

    def _headlines(self, sym: str, n: int = 12) -> list[dict]:
        items = [it for it in self.news.items.values() if sym in (it.get("symbols") or [])]
        items.sort(key=lambda x: x["published"], reverse=True)
        return items[:n]

    def _news_sig(self, sym: str) -> str:
        heads = [it.get("id") or it["title"] for it in self._headlines(sym, 5) if it.get("impact", 0) >= 0.5]
        return hashlib.sha1("|".join(map(str, heads)).encode()).hexdigest()[:10]

    def needs_review(self, sym: str, shock: dict | None, now: datetime) -> bool:
        r = self.store.get(self.key(sym))
        if not r:
            return True
        if r.get("shock_sig") != _shock_sig(shock) or r.get("news_sig") != self._news_sig(sym):
            return True
        try:
            return now - datetime.fromisoformat(r["generated_at"]) > REVIEW_TTL
        except (KeyError, ValueError, TypeError):
            return True

    def has_new_news(self, sym: str) -> bool:
        """Material company headlines (impact >= 0.5) that the stored review hasn't seen."""
        if not any(it.get("impact", 0) >= 0.5 for it in self._headlines(sym, 5)):
            return False
        r = self.store.get(self.key(sym))
        return not r or r.get("news_sig") != self._news_sig(sym)

    def pick(self, rows: list[dict], shocks: dict, now: datetime, top: int = 10, budget: int = 4, followed=()) -> list[str]:
        """Shocked stocks first (largest |z|), then any stock with material new
        headlines, then the screener's top picks (rechecked at least daily),
        skipping those with a current review; at most ``budget`` per refresh.
        A review costs money, so those ``followed`` (signals, picks, the model
        portfolio) go before all others that have a shock or news."""
        shocked = sorted(shocks, key=lambda s: -abs(shocks[s]["z"]))
        order = shocked + [r["symbol"] for r in rows if r["symbol"] not in shocks and self.has_new_news(r["symbol"])]
        order.sort(key=lambda s: s not in followed)  # stable: the order above within each half
        order += [r["symbol"] for r in rows[:top] if r["symbol"] not in order]
        return [s for s in order if self.needs_review(s, shocks.get(s), now)][:budget]

    def review(self, row: dict, shock: dict | None, now: datetime) -> dict | None:
        sym = row["symbol"]
        cur = self.m.currency
        heads = self._headlines(sym)
        payload = {
            "symbol": sym, "exchange_market": self.m.name, "company": row.get("name"), "sector": row.get("sector"),
            "today": now.date().isoformat(), "currency": cur, "price": row.get("price"),
            "recent_price_shock": shock or "none: no unusual market-adjusted move in the last 20 sessions",
            "returns_pct": {k: None if row.get(k) is None else round(100 * row[k], 1) for k in ("ret_20", "ret_60", "ret_120")},
            "fundamentals": {k: row.get(k) for k in ("pe", "fwd_pe", "sector_pe", "pb", "roe", "margin", "eps_growth",
                                                       "rev_growth", "de")},
            "base_fair_value": {"value": row.get("fair_value_base"), "from_peers": row.get("fv_peers"),
                                "peer_method": row.get("peers_basis"), "analyst_target_12m_discounted": row.get("fv_street"),
                                "analyst_target_12m": row.get("analyst_target"), "analysts": row.get("n_analysts"),
                                "confidence": row.get("fv_confidence")},
            "next_results": row.get("earnings_date"),
            "headlines_from_our_feeds": [f"{it['published']:%Y-%m-%d %H:%M} [{it.get('source')}] {it['title']}"
                                         for it in heads] or "none matched",
        }
        user = (f"Review {sym} ({row.get('name')}).\n" + _json(payload) +
                "\nWhat explains the recent price action, and is the base fair value still right?")
        with self.llm.task("valuation review", self.m.id):
            return self._ask(sym, user, heads, row, shock, now)

    def _ask(self, sym, user, heads, row, shock, now):
        raw, by = None, None
        if self.llm.has_grok:
            txt = self.llm.grok(SYSTEM, user, live_search=True, max_tokens=3000)
            raw, by = _parse(txt), "grok (live web and X search)"
        if raw is None and self.llm.has_claude:
            txt = self.llm.claude(SYSTEM + "\nRespond with JSON only.", user, max_tokens=6000, web_search=True)
            raw, by = _parse(txt), "claude (web search)"
        if raw is None:
            return None
        rev = clean_review(raw)
        rev.update({"symbol": sym, "by": by, "generated_at": now.isoformat(), "shock": shock,
                    "shock_sig": _shock_sig(shock), "news_sig": self._news_sig(sym),
                    "price_at_review": row.get("price"), "headlines_seen": len(heads)})
        self.store.put(self.key(sym), rev)
        return rev

    def run(self, screen: dict, shocks: dict, now: datetime, budget: int = 4, followed=()) -> int:
        if not self.llm.available or not screen or not screen.get("rows"):
            return 0
        rows = {r["symbol"]: r for r in screen["rows"]}
        done = 0
        for sym in self.pick(screen["rows"], shocks, now, budget=budget, followed=followed):
            if sym not in rows:
                continue
            try:
                if self.review(rows[sym], shocks.get(sym), now):
                    done += 1
            except Exception as e:
                log.warning("valuation review %s failed: %s", sym, e)
        return done


def _json(x) -> str:
    import json
    return json.dumps(x, default=str, indent=1)


def _parse(txt):
    if not txt:
        return None
    from ..llm.client import _extract_json
    try:
        v = _extract_json(txt)
        return v if isinstance(v, dict) else None
    except Exception:
        return None


def apply(base_fv: float | None, analyst_target: float | None, fv_ex_analyst: float | None, shock: dict | None,
          rev: dict | None) -> dict:
    """Combine the base fair value with the shock state and any review.

    Every base leg (EPS, sector P/E, the consensus target) predates the news,
    so a review scales the whole base by its estimated change in intrinsic
    value, weighted by its confidence. An unexplained drop takes the lower of
    the base and the base without the consensus target, so a missing review
    can never raise a value. Returns fair_value plus a status, flag and note."""
    if rev is not None and (rev.get("shock_sig") == _shock_sig(shock) or shock is None):
        adj = rev["intrinsic_value_impact_pct"] / 100 * rev["confidence"]
        c = rev["classification"]
        flag = None
        if c == "structural" and rev["intrinsic_value_impact_pct"] <= -5:
            flag = "structural_hit"
        elif shock and shock["kind"] == "drop" and c in ("temporary", "noise") \
                and rev["intrinsic_value_impact_pct"] > -5 and rev["confidence"] >= 0.6:
            flag = "possible_overreaction"
        return {"fair_value": None if base_fv is None else base_fv * (1 + adj), "valuation_status": "reviewed",
                "valuation_flag": flag, "valuation_adj_pct": round(100 * adj, 2),
                "valuation_note": f"{c.capitalize()}: {rev['cause']}" if rev.get("cause") else c.capitalize()}
    if shock:
        fv = base_fv
        if shock["kind"] == "drop" and fv_ex_analyst is not None:
            fv = fv_ex_analyst if fv is None else min(fv, fv_ex_analyst)
        return {"fair_value": fv, "valuation_status": "review_needed", "valuation_flag": "unexplained_shock",
                "valuation_adj_pct": None,
                "valuation_note": (f"Unexplained {shock['kind']} of {shock['excess_pct']:+.1f}% vs the market "
                                   f"(z {shock['z']:+.1f}) since {shock['date']}: not yet checked against the news, "
                                   "so the consensus target may predate it")}
    return {"fair_value": base_fv, "valuation_status": "base", "valuation_flag": None, "valuation_adj_pct": None,
            "valuation_note": None}
