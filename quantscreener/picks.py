"""Daily picks: once each trading day, before the open, the best of the buy
list is written down and never edited afterwards.

A pick is bought at that day's open and kept for as long as the tested rule
keeps it: it is sold at the open after a weekly review finds it outside the top
30% (a results trade ends after 63 sessions instead). A stock that is still
open from an earlier list is shown with its date, and counts once. Lists
from before 28 December 2026 carried a 10-session target and a stop; they are
followed to their end by that plan and counted apart.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, timedelta

import pandas as pd

from .book import SELL_UNDER, next_review, sold_on
from .equity import ranking as rk

BUY = "Buy list"
RESULTS = "Good results"
PER_SEGMENT = 3       # up to 3 large, 3 mid and 3 small caps
MAX_PICKS = 6         # markets without segments
SEGMENT_ORDER = ("large", "mid", "small")
MAX_PER_INDUSTRY = 2  # over the whole list: five banks are one bet, not five
MAX_PER_SECTOR = 3
HOLD_SESSIONS = 10    # lists with a target and a stop
KEEP_DAYS = 300
COST = 0.25           # % for the round trip, taken off every return shown


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def why(r: dict, kind: str = BUY) -> str:
    """The facts behind a pick, in words."""
    parts = []
    if kind == RESULTS:
        parts.append(f"the market liked its results (a move {r['results']['move']:.1f} times the usual size)")
    if _num(r.get("year_pct")) is not None:
        parts.append(f"{r['year_pct']:+.0f}% in a year")
    elif _num(r.get("ret_250")) is not None:
        parts.append(f"{100 * r['ret_250']:+.0f}% in a year")
    h = _num(r.get("from_high_pct"))
    if h is not None:
        parts.append("at its 52-week high" if h > -1 else f"{abs(h):.0f}% below its 52-week high")
    m, st = _num(r.get("score_momentum")), _num(r.get("score_steady"))
    if m is not None and st is not None:
        parts.append(f"momentum {m:.0f}, steadiness {st:.0f} of 100")
    if r.get("earnings_date"):
        parts.append(f"next results {rk._day(r['earnings_date'])}")
    return "; ".join(parts)


def select(rows: list[dict], left_out: list | None = None) -> list[dict]:
    """The best of the buy list and fresh results trades: up to 3 a segment, no
    industry or sector filling the list, none with a caution against it. What
    ranked high enough but was passed over goes to `left_out` with the reason."""
    skipped = [] if left_out is None else left_out
    cands = []
    for r in rows:
        kind = RESULTS if r.get("good_results") else BUY if r.get("signal") == BUY else None
        if r.get("signal") == "Wait":
            skipped.append({"symbol": r["symbol"], "score": _num(r.get("score")), "why": r.get("gate_note") or "waiting"})
        elif kind and _num(r.get("price")):
            cands.append((kind != RESULTS, -(_num(r.get("score")) or 0), r["symbol"], kind, r))
    segs = any(r.get("segment") for r in rows)
    chosen, used = [], Counter()
    for *_, kind, r in sorted(cands, key=lambda x: x[:3]):
        seg, ind, sec = r.get("segment") if segs else "all", r.get("industry"), r.get("sector")
        if (segs and seg not in SEGMENT_ORDER) or used["seg", seg] >= (PER_SEGMENT if segs else MAX_PICKS):
            continue
        full = ind if ind and used["ind", ind] >= MAX_PER_INDUSTRY else sec if sec and used["sec", sec] >= MAX_PER_SECTOR else None
        if r.get("cautions") or full:
            skipped.append({"symbol": r["symbol"], "score": _num(r.get("score")), "why": r["cautions"][0]["text"] if r.get("cautions") else f"enough of {full} already"})
            continue
        chosen.append((kind, r))
        used.update([("seg", seg), ("ind", ind), ("sec", sec)])
    if segs:
        chosen = [x for seg in SEGMENT_ORDER for x in chosen if x[1].get("segment") == seg]
    keep = ("symbol", "name", "sector", "industry", "segment", "signal", "giant", "earnings_date", "street_label")
    nums = ("score", "price", "traded", "win_21", "avg_21", "win_63", "avg_63", "low_21", "mid_21", "high_21", "low_63", "mid_63", "high_63", "fair_value", "upside_pct", "street_upside_pct")
    return [{**{k: r.get(k) for k in keep}, **{k: _num(r.get(k)) for k in nums}, **_results_odds(kind), "kind": kind, "why": why(r, kind)} for kind, r in chosen]


def _results_odds(kind: str) -> dict:
    """Results trades were measured on their own."""
    out = {}
    for h in (21, 63) if kind == RESULTS else ():
        o = rk.odds(RESULTS, False, h)
        out |= {f"win_{h}": o["up_pct"], f"avg_{h}": o["avg_pct"]} if o else {}
    return out


def weakest(rows: list[dict], per_segment: int = PER_SEGMENT) -> list[dict]:
    """The bottom of the ranking: the group that lagged most reliably in the tests."""
    out = []
    for seg in SEGMENT_ORDER if any(r.get("segment") for r in rows) else (None,):
        low = sorted((r for r in rows if r.get("signal") == "Avoid" and (seg is None or r.get("segment") == seg)), key=lambda r: r["score"])
        out += [{**{k: r.get(k) for k in ("symbol", "name", "segment", "industry", "price", "score", "year_pct", "from_high_pct", "win_63", "avg_63")}} for r in low[:per_segment]]
    return out


def index_view(fc: dict | None) -> dict | None:
    path = ((fc or {}).get("daily") or {}).get("path") or []
    if not path:
        return None
    p = path[0]
    return {"date": p["date"], "p_up": p.get("p_up"), "low90": p.get("q05"), "median": p.get("q50"),
            "high90": p.get("q95"), "headline": (fc or {}).get("headline")}


class DailyPicks:
    def __init__(self, store, m):
        self.store, self.m = store, m

    def _key(self, d: str) -> str:
        return f"picks:{self.m.id}:{d}"

    def _index_key(self) -> str:
        return f"picks:{self.m.id}:days"

    def days(self) -> list[str]:
        return list(self.store.get(self._index_key()) or [])

    def get(self, d: str) -> dict | None:
        return self.store.get(self._key(d))

    def freeze(self, screen: dict | None, fc: dict | None, now: datetime, active: bool, history=None, reviews: dict | None = None) -> dict | None:
        """Write today's list once: from the hour before the open (or the first
        refresh after it) on a trading day, if the screener has fresh rows.
        `history(symbol)` lets it see which earlier picks are still open."""
        cal = self.m.cal
        today = now.date()
        if not active or not cal.is_trading_day(today) or not screen or not screen.get("rows"):
            return None
        d, as_of = today.isoformat(), (screen.get("ranking") or {}).get("as_of")
        if self.get(d) is not None or (as_of and rk.behind(cal, as_of, cal.previous_trading_day(today)) >= rk.STALE):
            return None  # written already, or the ranking is too old to buy on
        rows, left = screen["rows"], []
        since = self.open_since(history, now, reviews) if history else {}
        picks = select(rows, left)
        for p in picks:
            p["since"] = since.get(p["symbol"])  # None: new today
        rec = {"date": d, "market": self.m.id, "rule": "ranking", "made_at": now.isoformat(timespec="minutes"),
               "before_open": now < datetime.combine(today, cal.open, cal.tz), "screen_at": screen.get("generated_at"),
               "ranking_as_of": as_of, "rated": bool(screen.get("rated")),
               "index": index_view(fc), "picks": picks, "avoid": weakest(rows), "left_out": sorted(left, key=lambda x: -(x["score"] or 0))[:8]}
        self.store.put(self._key(d), rec)
        self.store.put(self._index_key(), ([d] + [x for x in self.days() if x != d])[:KEEP_DAYS])
        return rec

    def open_since(self, history, now: datetime, reviews: dict | None) -> dict[str, str]:
        """{symbol: date of the list it came with} for picks of the ranking that are still open."""
        rep = self.report(history, now, reviews)
        return {p["symbol"]: p["date"] for p in rep["positions"] if p["status"] in ("open", "waiting")}

    # -------------------------------------------------------------- outcomes
    @staticmethod
    def follow(pick: dict, made: date, before_open: bool, bars: pd.DataFrame | None, reviews: dict | None, cal, now: datetime, index: pd.Series | None = None) -> dict:
        """A pick of the ranking so far: bought at the open of its day (or, for a
        late list, at the price it showed), sold by the weekly rule. Entry and
        exit come from today's price history, so splits don't distort them."""
        if bars is None or bars.empty:
            return {"status": "no data"}
        days = pd.Index([ts.date() for ts in bars.index])
        held = bars[days >= made]
        if held.empty:
            return {"status": "waiting"}
        first = held.index[0].date()
        entry = float(held["open"].iloc[0]) if before_open else pick["price"]
        out = None
        if pick.get("kind") == RESULTS:
            end = cal.next_trading_days(cal.previous_trading_day(made), rk.RESULTS_HOLD)[-1]
            if end < now.date() or (end == now.date() and now >= cal.session_close(end)):
                h = held[[ts.date() <= end for ts in held.index]]
                out = ("time", h.index[-1].date(), float(h["close"].iloc[-1]), None)
        else:
            s = sold_on(reviews, pick["symbol"], first)
            if s:
                h = held[[ts.date() >= s[0] for ts in held.index]]
                if len(h):
                    out = ("sold", h.index[0].date(), float(h["open"].iloc[0]), s[1])
        status, end, px, rank = out or ("open", held.index[-1].date(), float(held["close"].iloc[-1]), None)
        ret = lambda p: round(100 * (p / entry - 1) - COST, 2)
        res = {"status": status, "entry_date": first.isoformat(), "entry": round(entry, 4), "exit_date": end.isoformat() if out else None,
               "exit": round(px, 4), "rank_out": rank, "return_pct": ret(px), "sessions": int(sum(ts.date() <= end for ts in held.index))}
        for h in (21, 63):  # as the odds were measured: the close h sessions after the close before the entry
            if len(held) >= h and cal.session_close(held.index[h - 1].date()) <= now:
                res[f"day_{h}_pct"] = ret(float(held["close"].iloc[h - 1]))
        if index is not None and len(index):
            # bought or sold at an open: the index counts from (or to) the close before it
            before = index[[ts.date() < first for ts in index.index]].dropna()
            until = index[[ts.date() < end or (ts.date() == end and status != "sold") for ts in index.index]].dropna()
            if len(before) and len(until):
                res["index_pct"] = round(100 * (float(until.iloc[-1]) / float(before.iloc[-1]) - 1), 2)
        return res

    @staticmethod
    def mark(pick: dict, made: date, before_open: bool, bars: pd.DataFrame, sessions_after: list[date], over: date) -> dict:
        """A pick from before the ranking, through the plan it was published with:
        target, stop, or 10 sessions. A day that touched both counts as the stop.
        `over`: the last day that has closed."""
        if bars is None or bars.empty:
            return {"status": "no data"}
        win = bars[(bars.index.date >= made)] if before_open else bars[bars.index.date > made]
        if win.empty:
            return {"status": "waiting", "entry": pick["price"] if not before_open else None}
        entry = float(win["open"].iloc[0]) if before_open else pick["price"]
        if before_open and not (pick["stop"] < entry < pick["target"]):
            # it opened beyond the stop or the target: the plan was void, so no trade
            return {"status": "not entered", "entry": round(entry, 4), "exit_date": win.index[0].date().isoformat(),
                    "note": "opened below the stop" if entry <= pick["stop"] else "opened above the target"}
        due = sessions_after[HOLD_SESSIONS - 1] if len(sessions_after) >= HOLD_SESSIONS else None
        if due is not None:
            win = win[win.index.date <= due]
        out = None
        for ts, b in win.iterrows():
            if b["low"] <= pick["stop"]:
                out = ("stop", ts.date(), min(pick["stop"], float(b["open"])))
            elif b["high"] >= pick["target"]:
                out = ("target", ts.date(), max(pick["target"], float(b["open"])))
            if out:
                break
        last_d = win.index[-1].date()
        if out is None and due is not None and last_d == due <= over:
            out = ("time", due, float(win["close"].iloc[-1]))
        if out:
            status, d, px = out
        else:
            status, d, px = "open", last_d, float(win["close"].iloc[-1])
        return {"status": status, "entry": round(entry, 4), "exit_date": d.isoformat(), "exit": round(px, 4),
                "return_pct": round(100 * (px / entry - 1), 2), "sessions": int(len(win[win.index.date <= d]))}

    def report(self, history, now: datetime, reviews: dict | None = None, days: int = 40) -> dict:
        """Today's list (or the latest one), every position the lists have opened,
        and the lists from before the ranking marked by their own plan.
        `history(symbol)` returns daily OHLC bars in the exchange's time zone."""
        cal, bars = self.m.cal, {}

        def hist(sym):
            if sym not in bars:
                bars[sym] = history(sym)
            return bars[sym]
        try:
            index = hist(self.m.index_symbol)["close"]
        except Exception:
            index = None
        lists, positions, old, by_key = [], [], [], {}
        for d in reversed(self.days()):  # oldest first: a stock is one position until it is sold
            rec = self.get(d)
            if not rec:
                continue
            made, ranked = date.fromisoformat(d), rec.get("rule") == "ranking"
            marked = []
            for p in rec.get("picks", []):
                cur = by_key.get(p["symbol"])
                if ranked and cur and (cur["status"] in ("open", "waiting") or (cur.get("exit_date") or "") > d):
                    marked.append({**p, **{k: cur.get(k) for k in ("status", "entry_date", "entry", "return_pct", "index_pct")}, "since": cur["date"]})
                    continue
                try:
                    if ranked:
                        res = self.follow(p, made, rec.get("before_open", True), hist(p["symbol"]), reviews, cal, now, index)
                    else:
                        after = cal.next_trading_days(made, HOLD_SESSIONS, include_start=rec.get("before_open", True))
                        res = self.mark(p, made, rec.get("before_open", True), hist(p["symbol"]), after, now.date() - timedelta(days=now < cal.session_close(now.date())))
                except Exception as e:  # one bad symbol must not hide the rest
                    res = {"status": "error", "error": str(e)}
                row = {**p, **res, "since": None}
                marked.append(row)
                (positions if ranked else old).append({"date": d, **row})
                if ranked:
                    by_key[p["symbol"]] = positions[-1]
            lists.append({**rec, "picks": marked})
        lists.reverse()
        today = now.date().isoformat()
        order = {"open": 0, "waiting": 0}
        positions.sort(key=lambda p: (order.get(p["status"], 1), -date.fromisoformat(p.get("exit_date") or p["date"]).toordinal(), -(p.get("score") or 0)))
        return {"market": self.m.id, "generated_at": now.isoformat(), "today": today, "currency": self.m.currency,
                "latest": lists[0] if lists else None, "is_today": bool(lists and lists[0]["date"] == today),
                "history": [x for x in lists[1:] if x.get("rule") != "ranking"][:days], "positions": positions[:200],
                "stats": _stats(positions), "old_stats": _old_stats(old), "next_review": next_review(cal, now).isoformat(),
                "rules": {"per_segment": PER_SEGMENT if self.m_has_segments() else None, "max_picks": MAX_PICKS, "sell_under": round(100 * SELL_UNDER),
                          "results_hold": rk.RESULTS_HOLD, "max_per_industry": MAX_PER_INDUSTRY, "max_per_sector": MAX_PER_SECTOR}}

    def m_has_segments(self) -> bool:
        return bool(getattr(self.m, "segments", None))


def _avg(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 2) if xs else None


def _won(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return round(100 * sum(x > 0 for x in xs) / len(xs), 1) if xs else None


def _stats(positions: list[dict]) -> dict:
    """The record of the ranking's picks, each stock once, after costs. The odds
    shown with a pick are for 21 and 63 sessions, so that is where it is judged."""
    live, done = [p for p in positions if p["status"] == "open"], [p for p in positions if p["status"] in ("sold", "time")]
    beat = lambda ps: _won([p["return_pct"] - p["index_pct"] for p in ps if p.get("index_pct") is not None])
    out = {"picks": len(positions), "open": len(live), "closed": len(done), "open_avg_pct": _avg([p["return_pct"] for p in live]), "open_beat_index_pct": beat(live),
           "closed_avg_pct": _avg([p["return_pct"] for p in done]), "closed_won_pct": _won([p["return_pct"] for p in done])}
    for h in (21, 63):
        x = [p[f"day_{h}_pct"] for p in positions if p.get(f"day_{h}_pct") is not None]
        out[f"day_{h}"] = {"n": len(x), "won_pct": _won(x), "avg_pct": _avg(x)}
    out["by_segment"] = {seg: {"picks": len(ps), "open": sum(p["status"] == "open" for p in ps), "avg_pct": _avg([p.get("return_pct") for p in ps])}
                         for seg in SEGMENT_ORDER if (ps := [p for p in positions if p.get("segment") == seg])}
    return out


def _old_stats(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    closed = [r for r in rows if r.get("status") in ("target", "stop", "time")]
    rets = [r["return_pct"] for r in closed]
    n = lambda s: sum(r.get("status") == s for r in rows)
    return {"picks": len(rows), "closed": len(closed), "open": n("open"), "not_entered": n("not entered"), "hit_target": n("target"),
            "hit_stop": n("stop"), "timed_out": n("time"), "won_pct": _won(rets), "avg_pct": _avg(rets)}
