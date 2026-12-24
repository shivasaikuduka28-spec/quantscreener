"""Daily picks: once each trading day, before the open, the screener's best buy
candidates are written down with an entry zone, a 10-session target and a stop,
and never edited afterwards. Every refresh then marks each pick against the
prices that followed: target hit, stop hit, closed after 10 sessions, or still
open. So the section shows today's list and an honest record of earlier lists.
"""
from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime

import pandas as pd

BUY = ("Strong buy candidate", "Buy candidate")
HOLD_SESSIONS = 10
MAX_PICKS = 5        # markets without segments (US)
PER_SEGMENT = 3      # India: up to 3 large, 3 mid and 3 small caps
SEGMENT_ORDER = ("large", "mid", "small")
MIN_REWARD_RISK = 1.2
MAX_PER_INDUSTRY = 2  # over the whole list: five banks are one bet, not five
MAX_PER_SECTOR = 3
KEEP_DAYS = 60


def _num(x):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def why(r: dict) -> str:
    """A short reason from the row: the strongest factor scores and the checks."""
    parts = []
    legs = [("value", r.get("score_value")), ("quality", r.get("score_quality")),
            ("momentum", r.get("score_momentum")), ("ML model", r.get("score_ml"))]
    strong = [f"{n} {v:.0f}" for n, v in sorted(((n, _num(v)) for n, v in legs if _num(v) is not None),
                                                 key=lambda x: -x[1]) if v >= 60][:2]
    if strong:
        parts.append("strong " + ", ".join(strong))
    up = _num(r.get("upside_pct"))
    if up is not None:
        parts.append(f"{up:+.0f}% to fair value")
    p = _num(r.get("p_up_10d"))
    if p is not None:
        parts.append(f"P(up in 10 sessions) {100 * p:.0f}%")
    if r.get("valuation_status") == "reviewed":
        parts.append("news-checked")
    su = _num(r.get("street_upside_pct"))
    if su is not None:
        parts.append(f"Street target {su:+.0f}%")
    return "; ".join(parts)


def select(rows: list[dict], n: int = MAX_PICKS, min_rr: float = MIN_REWARD_RISK, held: set[str] | frozenset = frozenset(),
           left_out: list | None = None) -> list[dict]:
    """Buy candidates with a trade plan worth taking (reward/risk >= min_rr) and
    no results date inside the holding window, best score first. Stocks that are
    still an open pick (`held`) are not picked again, and no industry or sector
    may fill the list. What was passed over for those reasons goes to `left_out`."""
    out, skipped = [], [] if left_out is None else left_out
    for r in rows:
        if r.get("signal") not in BUY or r.get("valuation_flag") in ("unexplained_shock", "structural_hit"):
            continue
        price, tgt, stop, rr = (_num(r.get(k)) for k in ("price", "target_10d", "stop_loss", "reward_risk"))
        if not price or not tgt or not stop or rr is None or rr < min_rr or not (stop < price < tgt):
            continue
        e = r.get("earnings_in_sessions")
        if e is not None and _num(e) is not None and 0 <= _num(e) <= HOLD_SESSIONS:
            continue
        out.append(r)
    out.sort(key=lambda r: -(_num(r.get("score")) or 0))
    segs = any(r.get("segment") for r in rows)
    chosen, used = [], Counter()
    for r in out:
        seg, ind, sec = r.get("segment") if segs else "all", r.get("industry"), r.get("sector")
        if (segs and seg not in SEGMENT_ORDER) or used["seg", seg] >= (PER_SEGMENT if segs else n):
            continue
        if r["symbol"] in held:
            skipped.append({"symbol": r["symbol"], "why": "already an open pick"})
        elif (ind and used["ind", ind] >= MAX_PER_INDUSTRY) or (sec and used["sec", sec] >= MAX_PER_SECTOR):
            full = ind if ind and used["ind", ind] >= MAX_PER_INDUSTRY else sec
            skipped.append({"symbol": r["symbol"], "why": f"enough of {full} already"})
        else:
            chosen.append(r)
            used.update([("seg", seg), ("ind", ind), ("sec", sec)])
    out = [r for seg in SEGMENT_ORDER for r in chosen if r.get("segment") == seg] if segs else chosen
    return [{
        "symbol": r["symbol"], "name": r.get("name"), "sector": r.get("sector"), "segment": r.get("segment"),
        "signal": r.get("signal"),
        "score": _num(r.get("score")), "price": _num(r.get("price")),
        "entry_low": _num(r.get("entry_low")), "entry_high": _num(r.get("entry_high")),
        "target": _num(r.get("target_10d")), "stop": _num(r.get("stop_loss")),
        "reward_risk": _num(r.get("reward_risk")), "fair_value": _num(r.get("fair_value")),
        "upside_pct": _num(r.get("upside_pct")), "p_up_10d": _num(r.get("p_up_10d")),
        "street_rating": r.get("street_rating"), "why": why(r),
    } for r in out]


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

    def freeze(self, screen: dict | None, fc: dict | None, now: datetime, active: bool, history=None) -> dict | None:
        """Write today's list once: from the hour before the open (or the first
        refresh after it) on a trading day, if the screener has fresh rows.
        `history(symbol)` lets it see which earlier picks are still open."""
        cal = self.m.cal
        today = now.date()
        if not active or not cal.is_trading_day(today) or not screen or not screen.get("rows"):
            return None
        d = today.isoformat()
        if self.get(d) is not None:
            return None
        before_open = now < datetime.combine(today, cal.open, cal.tz)
        held, left = self.open_symbols(history, now) if history else set(), []
        rec = {"date": d, "market": self.m.id, "made_at": now.isoformat(timespec="minutes"),
               "before_open": before_open, "screen_at": screen.get("generated_at"),
               "index": index_view(fc), "picks": select(screen["rows"], held=held, left_out=left), "left_out": left[:8]}
        self.store.put(self._key(d), rec)
        self.store.put(self._index_key(), ([d] + [x for x in self.days() if x != d])[:KEEP_DAYS])
        return rec

    def open_symbols(self, history, now: datetime) -> set[str]:
        """Stocks of earlier lists whose pick has not ended yet."""
        rep = self.report(history, now, days=HOLD_SESSIONS + 6)
        lists = ([rep["latest"]] if rep["latest"] else []) + rep["history"]
        return {p["symbol"] for x in lists for p in x["picks"] if p.get("status") in ("open", "waiting")}

    # -------------------------------------------------------------- outcomes
    @staticmethod
    def mark(pick: dict, made: date, before_open: bool, bars: pd.DataFrame, sessions_after: list[date]) -> dict:
        """Follow one pick through the daily bars after it was made. Entry: the
        pick day's open when it was made before the open, else the price then.
        A day that touched both stop and target counts as the stop."""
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
        if out is None and due is not None and last_d == due:
            out = ("time", due, float(win["close"].iloc[-1]))
        if out:
            status, d, px = out
        else:
            status, d, px = "open", last_d, float(win["close"].iloc[-1])
        return {"status": status, "entry": round(entry, 4), "exit_date": d.isoformat(), "exit": round(px, 4),
                "return_pct": round(100 * (px / entry - 1), 2), "sessions": int(len(win[win.index.date <= d]))}

    def report(self, history, now: datetime, days: int = 30) -> dict:
        """Today's list (or the latest one) and every earlier pick marked to market.
        `history(symbol)` returns daily OHLC bars in the exchange's time zone."""
        cal = self.m.cal
        lists, rows = [], []
        for d in self.days()[:days]:
            rec = self.get(d)
            if not rec:
                continue
            made = date.fromisoformat(d)
            after = cal.next_trading_days(made, HOLD_SESSIONS, include_start=rec.get("before_open", True))
            marked = []
            for p in rec.get("picks", []):
                try:
                    res = self.mark(p, made, rec.get("before_open", True), history(p["symbol"]), after)
                except Exception as e:  # one bad symbol must not hide the rest
                    res = {"status": "error", "error": str(e)}
                marked.append({**p, **res})
                rows.append({"date": d, **p, **res})
            lists.append({**rec, "picks": marked})
        closed = [r for r in rows if r.get("status") in ("target", "stop", "time")]
        live = [r for r in rows if r.get("status") == "open"]
        rets = [r["return_pct"] for r in closed if r.get("return_pct") is not None]
        stats = {
            "days": len(lists), "picks": len(rows), "closed": len(closed), "open": len(live),
            "not_entered": sum(r.get("status") == "not entered" for r in rows),
            "hit_target": sum(r["status"] == "target" for r in closed),
            "hit_stop": sum(r["status"] == "stop" for r in closed),
            "timed_out": sum(r["status"] == "time" for r in closed),
            "win_rate": round(sum(x > 0 for x in rets) / len(rets), 3) if rets else None,
            "avg_return_pct": round(sum(rets) / len(rets), 2) if rets else None,
            "open_avg_return_pct": round(sum(r["return_pct"] for r in live) / len(live), 2) if live else None,
        }
        by_seg = {}
        for seg in SEGMENT_ORDER:
            rs = [r["return_pct"] for r in closed if r.get("segment") == seg and r.get("return_pct") is not None]
            n_all = sum(r.get("segment") == seg for r in rows)
            if n_all:
                by_seg[seg] = {"picks": n_all, "closed": len(rs),
                               "win_rate": round(sum(x > 0 for x in rs) / len(rs), 3) if rs else None,
                               "avg_return_pct": round(sum(rs) / len(rs), 2) if rs else None}
        stats["by_segment"] = by_seg
        today = now.date().isoformat()
        return {"market": self.m.id, "generated_at": now.isoformat(), "today": today,
                "latest": lists[0] if lists else None, "is_today": bool(lists and lists[0]["date"] == today),
                "history": lists[1:], "stats": stats,
                "rules": {"max_picks": MAX_PICKS, "per_segment": PER_SEGMENT if self.m_has_segments() else None,
                          "min_reward_risk": MIN_REWARD_RISK, "hold_sessions": HOLD_SESSIONS,
                          "max_per_industry": MAX_PER_INDUSTRY, "max_per_sector": MAX_PER_SECTOR}}

    def m_has_segments(self) -> bool:
        return bool(getattr(self.m, "segments", None))
