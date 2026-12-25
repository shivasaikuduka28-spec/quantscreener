"""The model portfolio: a paper portfolio run on the ranking, by the rule that
was tested, with every trade written down before it happens.

Once a week, on the close of the week's last session, `decide` compares the
holdings with the latest ranking. What it says is traded at the next session's
open. research/strategy.py tests this very function on NSE's files since 2012.

`Book` runs it live. Orders are stored (and pushed) as soon as the review is
made, so the record can't be written with hindsight, and they are filled at
whatever the next open turns out to be.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from .equity import ranking as rk

NAMES = 20             # equal money in each
MAX_PER_INDUSTRY = 3
SELL_UNDER = 0.70      # sold once it is no longer in the top 30% of the list
SIDE = 0.00125         # costs of one trade: 0.25% for the round trip
STUCK = 10             # sessions to wait for a suspended stock to trade before counting it at its last price
RULE = f"{NAMES} names, {MAX_PER_INDUSTRY} an industry, sold under {SELL_UNDER:.0%}; {rk.VERSION}"


def decide(rank: np.ndarray, held: list[int], group: list, n: int = NAMES, cap: int = MAX_PER_INDUSTRY, sell_under: float = SELL_UNDER,
           blocked: np.ndarray | None = None) -> tuple[list[int], list[int]]:
    """(sell, buy) for the next open. `rank` is 0 (worst) to 1 for each stock,
    NaN for one that is no longer on the list; `held` and the result are its
    positions in `rank`; `group` its industry. Buys come best first."""
    sell = [j for j in held if not rank[j] >= sell_under]
    keep = {j for j in held if j not in sell}
    used, buy = Counter(group[j] for j in keep), []
    for j in np.argsort(-np.where(np.isfinite(rank), rank, -1.0), kind="stable"):
        if len(keep) + len(buy) >= n or not rank[j] > max(sell_under, 0.5):
            break
        if j in keep or (blocked is not None and blocked[j]) or (cap and used[group[j]] >= cap):
            continue
        buy.append(int(j))
        used[group[j]] += 1
    return sell, buy


# ---------------------------------------------------------------- the calendar of the rule
def week_end(cal, d: date) -> date:
    """The latest session, not after `d`, that was the last one of its week."""
    s = d if cal.is_trading_day(d) else cal.previous_trading_day(d)
    while cal.next_trading_days(s, 1)[0].isocalendar()[:2] == s.isocalendar()[:2]:
        s = cal.previous_trading_day(s)
    return s


def next_open(cal, now: datetime) -> date:
    """The first session whose open is still ahead."""
    d = now.date()
    if cal.is_trading_day(d) and now < datetime.combine(d, cal.open, cal.tz):
        return d
    return cal.next_trading_days(d, 1)[0]


def next_review(cal, now: datetime) -> date:
    """The next close on which the week ends."""
    d = now.date()
    if not cal.is_trading_day(d) or now >= cal.session_close(d):
        d = cal.next_trading_days(d, 1)[0]
    while cal.next_trading_days(d, 1)[0].isocalendar()[:2] == d.isocalendar()[:2]:
        d = cal.next_trading_days(d, 1)[0]
    return d


def log_review(store, m, ranking: dict | None, now: datetime) -> dict[str, dict]:
    """Every weekly review's ranks, a bit over a year of them: {week: {as_of, for,
    ranks}}. Whatever was bought on the ranking (portfolio, picks, signals) is
    sold by looking here, so days without a refresh change nothing."""
    key = f"reviews:{m.id}"
    kept = store.get(key) or {}
    if ranking and ranking.get("rows"):
        week = week_end(m.cal, date.fromisoformat(ranking["as_of"])).isoformat()
        if week not in kept and week > max(kept, default=""):
            kept[week] = {"as_of": ranking["as_of"], "for": next_open(m.cal, now).isoformat(), "ranks": {s: r["rank"] for s, r in ranking["rows"].items()}}
            kept = dict(sorted(kept.items())[-60:])
            store.put(key, kept)
    return kept


def sold_on(reviews: dict[str, dict] | None, sym: str, bought: date) -> tuple[date, float | None] | None:
    """(the open at which the rule sells, the rank that decided it) for a stock
    bought on a given day, or None while it is kept."""
    for week in sorted(reviews or {}):
        r = reviews[week]
        if r["for"] > bought.isoformat():
            rank = r["ranks"].get(sym)
            if rank is None or rank < 100 * SELL_UNDER:
                return date.fromisoformat(r["for"]), rank
    return None


class Book:
    """The live portfolio, in units of its starting money (1.0). A holding's
    value moves with its adjusted price between two dates of today's price
    history, so later splits and dividends can't distort it."""

    def __init__(self, store, m, side: float = SIDE):
        self.store, self.m, self.side = store, m, side

    # ------------------------------------------------------------ state
    def state(self) -> dict | None:
        b = self.store.get(f"book:{self.m.id}")
        if b and b.get("rule") != RULE:  # another rule needs a record of its own
            self.store.put(f"book:{self.m.id}:until {b.get('marked')}", b)
            return None
        return b

    def step(self, ranking: dict | None, prices: dict[str, pd.DataFrame], groups: dict[str, str], now: datetime,
             indices: dict[str, pd.Series] | None = None, history=None) -> dict | None:
        """Fill what is due, mark every session that has finished, and hold the
        weekly review. Returns the new orders if one was held."""
        b = self.state()
        px = _Bars(prices, history)
        before = None if b is None else (b["marked"], len(b["holdings"]), len(b["trades"]), len((b.get("orders") or {}).get("pending", [])))
        if b is not None:
            self._run(b, px, indices or {}, now)
        orders = self._review(b, ranking, groups, now)
        if orders:
            b = b or {"rule": RULE, "started": None, "cash": 1.0, "holdings": {}, "trades": [], "nav": []}
            if not b["nav"]:
                last = _closed(self.m.cal, now)
                b["marked"] = last.isoformat()
                b["nav"] = [[b["marked"], 1.0, *(_at(indices, k, last) for k in ("Nifty 50", "Nifty 500"))]]
            b["orders"], b["decided_on"] = orders, orders["week"]
        if b is not None and (orders or before != (b["marked"], len(b["holdings"]), len(b["trades"]), len((b.get("orders") or {}).get("pending", [])))):
            self.store.put(f"book:{self.m.id}", b)
        self._px, self._b = px, b
        return orders

    # ------------------------------------------------------------ the weekly review
    def _review(self, b, ranking, groups, now) -> dict | None:
        rows = (ranking or {}).get("rows")
        if not rows or not now:
            return None
        week = week_end(self.m.cal, date.fromisoformat(ranking["as_of"])).isoformat()
        if b is not None and week <= (b.get("decided_on") or ""):
            return None
        held = list((b or {}).get("holdings") or {})
        syms = list(dict.fromkeys([*held, *rows]))
        rank = np.array([(rows.get(s) or {}).get("rank", np.nan) for s in syms], float) / 100
        why = {s: rk.waiting(rows.get(s)) for s in syms}
        group = [s if groups.get(s) in (None, "", "Other") else groups[s] for s in syms]  # unknown: a group of its own
        sell, buy = decide(rank, list(range(len(held))), group, blocked=np.array([bool(why[s]) for s in syms]))
        info = lambda j: {"symbol": syms[j], "rank": None if not np.isfinite(rank[j]) else round(100 * float(rank[j]), 1), "group": group[j]}
        got, lowest = set(sell) | set(buy) | set(range(len(held))), min((rank[j] for j in buy), default=1.0)
        passed = [{**info(j), "why": why[syms[j]] or f"already {MAX_PER_INDUSTRY} from its industry ({group[j]})"}
                  for j in np.argsort(-np.nan_to_num(rank), kind="stable") if j not in got and rank[j] >= lowest]
        return {"week": week, "as_of": ranking["as_of"], "source": ranking.get("source"), "made_at": now.isoformat(timespec="minutes"),
                "for": next_open(self.m.cal, now).isoformat(), "sell": [info(j) for j in sell], "buy": [info(j) for j in buy],
                "pending": [syms[j] for j in (*sell, *buy)], "passed_over": passed[:12], "first": b is None}

    # ------------------------------------------------------------ trading and marking
    def _run(self, b, px, indices, now):
        cal, last = self.m.cal, _closed(self.m.cal, now)
        d = date.fromisoformat(b["marked"])
        while True:
            d = cal.next_trading_days(d, 1)[0]
            if d > now.date():
                break
            over = d <= last
            o = b.get("orders")
            if o and o["pending"] and o["for"] <= d.isoformat():
                since = now - datetime.combine(d, cal.open, cal.tz)
                if over or (since > timedelta(0) and (since > timedelta(hours=1) or all(px.at(s, d, "open") for s in o["pending"]))):
                    self._fill(b, o, px, d, over)
            if not over:
                break
            for s, h in b["holdings"].items():
                self._move(h, s, px, d, "close")
            nav = b["cash"] + sum(h["value"] for h in b["holdings"].values())
            b["nav"].append([d.isoformat(), round(nav, 6), *(_at(indices, k, d) for k in ("Nifty 50", "Nifty 500"))])
            b["marked"] = d.isoformat()

    @staticmethod
    def _move(h: dict, s: str, px, d: date, kind: str) -> float | None:
        """Bring a holding's value to its price at `kind` on day d; returns that price."""
        new, old = px.at(s, d, kind), px.at(s, date.fromisoformat(h["at"][0]), h["at"][1])
        if not new or not old:
            return None  # no trade that day: the last value stands
        h["value"], h["at"] = h["value"] * new / old, [d.isoformat(), kind]
        return new

    def _fill(self, b, o, px, d, over):
        nav, day = b["nav"][-1][1], d.isoformat()
        for x in o["sell"]:
            s = x["symbol"]
            h = b["holdings"].get(s)
            if s not in o["pending"] or h is None:
                continue
            p = self._move(h, s, px, d, "open")
            if p is None:
                waited = len([t for t in self.m.cal.next_trading_days(date.fromisoformat(o["for"]), STUCK, True) if t <= d])
                if not over or waited < STUCK:
                    continue  # suspended: sold when it trades again
                p = px.last(s, d)
            money = h["value"] * (1 - self.side)
            b["cash"] += money
            b["trades"].append({"symbol": s, "group": h.get("group"), "entry_date": h["entry_date"], "entry": h["entry"], "exit_date": day, "exit": p,
                                "return_pct": round(100 * (money / h["paid"] - 1), 2), "rank": x["rank"],
                                "sessions": self._sessions(h["entry_date"], d)})
            del b["holdings"][s]
            o["pending"].remove(s)
        room = nav / NAMES
        for x in o["buy"]:
            s = x["symbol"]
            if s not in o["pending"]:
                continue
            p, money = px.at(s, d, "open"), min(room, b["cash"])
            if p and s not in b["holdings"] and len(b["holdings"]) < NAMES and money >= 0.2 * room:
                b["cash"] -= money
                b["holdings"][s] = {"group": x.get("group"), "entry_date": day, "entry": p, "paid": money, "value": money / (1 + self.side), "at": [day, "open"], "rank_in": x["rank"]}
                x["filled"] = p
            elif not p and not over:
                continue  # its first trade of the day hasn't come through yet
            o["pending"].remove(s)
        b["started"] = b["started"] or day
        o["done"] = day

    def _sessions(self, start: str, end: date) -> int:
        cal, d, n = self.m.cal, date.fromisoformat(start), 1
        while d < end:
            d, n = cal.next_trading_days(d, 1)[0], n + 1
        return n

    # ------------------------------------------------------------ what the page shows
    def report(self, rows: list[dict] | None, now: datetime) -> dict:
        b, by = getattr(self, "_b", None) or self.state(), {r["symbol"]: r for r in rows or []}
        cal = self.m.cal
        out = {"market": self.m.id, "currency": self.m.currency, "generated_at": now.isoformat(), "next_review": next_review(cal, now).isoformat(),
               "rule": {"names": NAMES, "per_industry": MAX_PER_INDUSTRY, "sell_under": round(100 * SELL_UNDER), "cost_round_trip_pct": 200 * self.side}}
        if not b:
            return {**out, "holdings": [], "trades": [], "orders": None, "curve": None, "stats": None}
        o, total, held = b.get("orders"), b["cash"], []
        selling = {x["symbol"] for x in (o or {}).get("sell", [])} & set((o or {}).get("pending", []))
        px = getattr(self, "_px", None)
        for s, h in b["holdings"].items():
            r = by.get(s) or {}
            ref, price = (px.at(s, date.fromisoformat(h["at"][0]), h["at"][1]) if px else None), r.get("price")
            value = h["value"] * (price / ref if price and ref else 1.0)
            total += value
            held.append({"symbol": s, "name": r.get("name"), "segment": r.get("segment"), "group": h.get("group"), "entry_date": h["entry_date"], "entry": h["entry"],
                         "price": price or ref, "return_pct": round(100 * (value / h["paid"] - 1), 2), "value": value, "rank": r.get("score"), "signal": r.get("signal"),
                         "sessions": self._sessions(h["entry_date"], now.date()), "plan": self._plan(s, r, selling, o)})
        for h in held:
            h["weight_pct"] = round(100 * h.pop("value") / total, 1)
        held.sort(key=lambda h: -(h["rank"] or 0))
        base = b["nav"][0]
        col = lambda k: [None if v[k] is None or not base[k] else round(100 * v[k] / base[k], 2) for v in b["nav"]]
        curve = {"dates": [v[0] for v in b["nav"]], "book": [round(100 * v[1], 2) for v in b["nav"]], "Nifty 50": col(2), "Nifty 500": col(3)}
        book = np.array([v[1] for v in b["nav"]] + [total])
        rets = [t["return_pct"] for t in b["trades"]]
        stats = {"since": b["started"], "return_pct": round(100 * (total - 1), 2), "worst_fall_pct": round(100 * float((book / np.maximum.accumulate(book) - 1).min()), 2),
                 "cash_pct": round(100 * b["cash"] / total, 1), "trades": len(rets), "sessions": len(b["nav"]) - 1,
                 "won_pct": round(100 * sum(r > 0 for r in rets) / len(rets), 1) if rets else None, "avg_pct": round(float(np.mean(rets)), 2) if rets else None}
        return {**out, "as_of": b["marked"], "holdings": held, "trades": b["trades"][::-1][:100], "orders": o, "curve": curve, "stats": stats}

    def _plan(self, s, r, selling, o) -> str:
        if s in selling:
            return f"sell at the open on {rk._day(o['for'])}"
        rank = r.get("score")
        if rank is None:
            return "off the list: sold after the next review"
        if rank < 100 * SELL_UNDER:
            return f"under {round(100 * SELL_UNDER)} now: sold after the next review if it stays there"
        return "keep"


class _Bars:
    """Open and close of each stock by date, from the app's price history."""

    def __init__(self, prices, history=None):
        self.prices, self.history, self.cache = prices or {}, history, {}

    def frame(self, s) -> pd.DataFrame | None:
        if s not in self.cache:
            df = self.prices.get(s)
            if df is None and self.history is not None:
                try:
                    df = self.history(s)
                except Exception:
                    df = None
            if df is not None and len(df):
                df = df[["open", "close"]].set_axis([ts.date() for ts in df.index])
                df = df[~df.index.duplicated(keep="last")]
            self.cache[s] = df
        return self.cache[s]

    def at(self, s, d: date, kind: str) -> float | None:
        df = self.frame(s)
        if df is None or d not in df.index:
            return None
        v = float(df.at[d, kind])
        return v if np.isfinite(v) and v > 0 else None

    def last(self, s, d: date) -> float | None:
        df = self.frame(s)
        c = None if df is None else df["close"][[x <= d for x in df.index]].dropna()
        return float(c.iloc[-1]) if c is not None and len(c) else None


def _closed(cal, now: datetime) -> date:
    """The latest session whose closing prices are final (sources correct them for an hour or so)."""
    d = now.date()
    return d if cal.is_trading_day(d) and now >= cal.session_close(d) + timedelta(hours=2) else cal.previous_trading_day(d)


def _at(indices: dict | None, name: str, d: date) -> float | None:
    s = (indices or {}).get(name)
    if s is None or not len(s):
        return None
    s = s[[(ts.date() if hasattr(ts, "date") else ts) <= d for ts in s.index]].dropna()
    return round(float(s.iloc[-1]), 2) if len(s) else None
