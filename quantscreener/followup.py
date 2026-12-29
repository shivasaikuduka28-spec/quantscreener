"""What became of each published signal, why, and what the rule says to do now.

A buy signal with no follow-up leaves its reader holding a stock after the
reason has gone. So every signal stays in view until it is closed and for a
month and a half afterwards, with:

* the move since the signal split into three parts that add up: the market, the
  stock's industry beyond the market, and the stock itself;
* one line on what to do. Signals of the ranking are kept until a weekly review
  finds the stock outside the top 30%; earlier ones follow the plan they were
  published with (target, stop, time limit) next to what the ranking says now;
* a phone alert, once, when it is time to sell.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from .book import SELL_UNDER, next_review, sold_on
from .equity.ranking import _day, shown
from .news.context import PRIVATE_BANKS, PSU_BANKS, SMALL_FINANCE
from .storage import RANKED

KEEP_DAYS = 45      # closed signals stay on the page this long
MIN_PEERS = 4       # an industry average needs this many other stocks
CLOSES = 130        # sessions of closes published for the "stock you own" check
BAD_FLAGS = ("structural_hit", "bad_news")
# state-run and private banks often part ways, and an average of all banks hides it: from 11 to 24 December 2026
# the first lagged the Nifty by 5% and the second beat it by 1.5%
KINDS = {"State-run banks": PSU_BANKS, "Private banks": PRIVATE_BANKS | SMALL_FINANCE}


def closes_frame(prices: dict[str, pd.DataFrame], n: int | None = None) -> pd.DataFrame:
    """Daily closes, one column a stock, indexed by plain dates."""
    cols = {}
    for s, df in (prices or {}).items():
        c = df["close"].astype(float)
        c.index = [ts.date() for ts in c.index]
        cols[s] = c[~c.index.duplicated(keep="last")]
    f = pd.DataFrame(cols).sort_index()
    return f if n is None else f.tail(n)


def groups_of(rows: list[dict]) -> dict[str, str]:
    """Each stock's comparison group: its kind of bank, its industry where we
    follow enough of them, else its sector."""
    ind = pd.Series({r["symbol"]: r.get("industry") for r in rows}, dtype=object)
    for kind, who in KINDS.items():
        here = [s for s in ind.index if s in who]
        if len(here) > MIN_PEERS:
            ind[here] = kind
    sec = pd.Series({r["symbol"]: r.get("sector") for r in rows}, dtype=object)
    n = ind.value_counts()
    return {s: (ind[s] if isinstance(ind[s], str) and n.get(ind[s], 0) > MIN_PEERS else sec[s]) for s in ind.index
            if isinstance(ind[s], str) or isinstance(sec[s], str)}


def group_move(closes: pd.DataFrame, groups: dict[str, str], sym: str, start: date, end: date) -> float | None:
    """Average return of the other stocks in the group between two closes."""
    g = groups.get(sym)
    peers = [s for s, x in groups.items() if x == g and s != sym and s in closes] if g else []
    w = closes.loc[(closes.index >= start) & (closes.index <= end), peers].ffill()
    if len(peers) < MIN_PEERS or len(w) < 2:
        return None
    r = (w.iloc[-1] / w.iloc[0] - 1).dropna()
    return float(r.mean()) if len(r) >= MIN_PEERS else None


def big_days(closes: pd.DataFrame, n: int = 6, look: int = 23, least: float = 0.01) -> dict[str, list[tuple[str, str, int]]]:
    """Each column's largest daily moves of the last month or so, by at least 1%:
    (the session before, that session, 1 for up or -1 for down)."""
    moves = closes.tail(look + 1).ffill().pct_change(fill_method=None).iloc[1:]
    before = dict(zip(moves.index, closes.index[-len(moves) - 1:-1])) if len(moves) else {}
    out = {}
    for s in moves:
        r = moves[s].dropna()
        r = r[r.abs() >= least]
        if len(r):
            out[s] = [(before[d].isoformat(), d.isoformat(), 1 if r[d] > 0 else -1) for d in r.abs().nlargest(n).index]
    return out


def reasons_first(x: dict, big: list[tuple[str, str, int]], on: dict[str, list[dict]], newest: list[dict], n: int = 3) -> list[dict]:
    """The headlines next to a signal: of the days that moved the stock most the way it went since
    (`big`, the largest first), then the newest."""
    way, end = 1 if (x.get("return_pct") or 0) > 0 else -1, x.get("exit_date") or "9999"
    # a signal of the ranking buys at the day's open, an older one bought at the close
    days = [d for _, d, w in big if w == way and d <= end and (d > x["entry_date"] or x.get("ranked") and d == x["entry_date"])]
    told = [on[d][0] for d in days if on.get(d)][:2]
    return (told + [e for e in newest if e not in told])[:n]


def index_move(index: pd.Series, start: date, end: date) -> float | None:
    w = index[(index.index >= start) & (index.index <= end)].dropna()
    return float(w.iloc[-1] / w.iloc[0] - 1) if len(w) >= 2 else None


def _n(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _money(x, cur):
    return f"{cur}{x:,.2f}"


def _place(row: dict | None) -> str:
    """"rank 43 of 100 (Neutral)". Nothing where no ranking passed the tests."""
    if not row or row.get("score") is None or row.get("signal") in (None, "Not rated"):
        return ""
    return f"rank {shown(row['score'])} of 100 ({row['signal']})"


def _look_twice(row: dict | None) -> str:
    c = (row or {}).get("cautions") or []
    return f" Look twice: {c[0]['text'][0].lower()}{c[0]['text'][1:]}." if c else ""


def ranked_action(sig: dict, row: dict | None, reviews: dict | None, cal, now: datetime) -> tuple[str, str, str | None]:
    """A signal of the ranking: (exit | watch | hold | closed, one plain sentence, why it ends if that needs saying)."""
    line, sym = round(100 * SELL_UNDER), sig["symbol"]
    if sig.get("outcome"):
        why = {"rank": f"a weekly review found it outside the top {100 - line}%", "time": "63 sessions after its results were over"}.get(sig["outcome"], sig["outcome"])
        return "closed", f"Sold on {_day(sig['exit_date'])}: {why}.", sig["outcome"]
    if sig.get("due_date"):
        last = sig["due_date"] <= now.date().isoformat()
        return "exit" if last else "hold", f"Bought on its results; sold at the close on {_day(sig['due_date'])}.{_look_twice(row)}", "time" if last else None
    s = sold_on(reviews, sym, date.fromisoformat(sig["entry_date"]))
    if s:
        place = "it is no longer on the list" if s[1] is None else f"it ranks {shown(s[1])} of 100, under {line}"
        return "exit", f"The weekly review says sell at the open on {_day(s[0].isoformat())}: {place}.", "rank"
    look = _day(next_review(cal, now).isoformat())
    if not row or row.get("score") is None:
        return "watch", f"Not ranked today. If that is still so after the close on {look}, the rule sells.", None
    if row["score"] < line:
        return "watch", f"Now {_place(row)}, under {line}. If it is still there after the close on {look}, the rule sells at the next open.{_look_twice(row)}", None
    return "hold", f"Keep: {_place(row)}. It is sold only once a weekly review finds it under {line}; the next one is after the close on {look}.{_look_twice(row)}", None


def action(sig: dict, row: dict | None, price: float | None, sessions_left: int, cur: str, told_to_go: bool = False) -> tuple[str, str, str | None]:
    """A signal from before the ranking, by the plan it was published with (as ranked_action).
    Where that plan just runs out, the ranking has the last word: it passed the tests, the
    plan didn't, and a stock can't be a sale here and one of the day's picks next to it.
    `told_to_go`: an alert has said that the reason to own it is gone. A point more in the
    next day's ranking doesn't take that back; a place the ranking would keep does."""
    now, place = (row or {}).get("signal"), _place(row)
    view = f" The ranking now has it at {place}." if place else ""
    bad, line = (row or {}).get("valuation_flag") in BAD_FLAGS or now == "Avoid", round(100 * SELL_UNDER)
    keep = f"the ranking would keep it: {place}. By its rule a stock is sold once a weekly review finds it under {line}.{_look_twice(row)}" if place and not bad and row["score"] >= line else ""
    how = {"stop": "its stop was hit", "target": "its target was reached", "time": "its time limit ran out",
           "withdrawn": "the screener dropped it"}
    if sig.get("outcome"):
        end = sig["outcome"]
        still = keep or ("the planned gain has been made." if end == "target" else "the reason for the trade has ended.") + view
        return "closed", f"Closed on {_day(sig['exit_date'])}: {how.get(end, end)}. If you still hold it, {still}", None if keep and end != "stop" else end
    stop, target = _n(sig.get("stop")), _n(sig.get("target"))
    if price is not None and stop is not None and price <= stop:
        return "exit", f"At or below its stop of {_money(stop, cur)}. The plan says sell.{view}", "stop"
    hit = price is not None and target is not None and price >= target
    if keep and (hit or not sessions_left):
        ends = f"Its target of {_money(target, cur)} has been reached and its plan ends there" if hit else f"Its plan ends with the close on {_day(sig['due_date'])}"
        return "hold" if now == "Buy list" else "watch", f"{ends}, but {keep}", None
    if hit:
        return "exit", f"At or above its target of {_money(target, cur)}. The plan says sell.{view}", "target"
    if bad:
        why = f"the ranking has it at {place}, the group that did worst in the tests" if now == "Avoid" else (row or {}).get("valuation_note") or "the news check found lasting damage"
        return "exit", f"The reason to own it has gone: {why}. Don't wait for the stop.", "gone"
    if told_to_go and not keep:
        still = f" It is now at {place}, still under the {line} it needs to be kept." if place else ""
        return "exit", f"The app has already said to sell this: the reason to own it had gone.{still}", "gone"
    if not sessions_left:
        return "exit", f"Its time limit ends with the close on {_day(sig['due_date'])}. The plan says sell by then.{view}", "time"
    left = f"{sessions_left} session{'' if sessions_left == 1 else 's'} left after today"
    plan = f"Keep the stop at {_money(stop, cur)}" if stop is not None else "Follow the plan"
    if now in ("Neutral", "Wait", "Hold"):
        return "watch", f"The ranking has it at {place}, so it would not be bought today: don't add to it. {plan}; {left}.{_look_twice(row)}", None
    return "hold", f"Plan still on. {plan}; {left}.{view}{_look_twice(row)}", None


def entry_now(sig: dict, df: pd.DataFrame | None) -> float | None:
    """The entry on today's price basis. The ranking's signals enter at an open, which
    the price history has adjusted for any split or dividend since; long holdings need that."""
    if sig.get("signal") in RANKED and not sig.get("outcome") and df is not None and len(df):
        d = date.fromisoformat(sig["entry_date"])
        o = df["open"][[ts.date() == d for ts in df.index]]
        if len(o) and _n(o.iloc[-1]):
            return float(o.iloc[-1])
    return _n(sig.get("entry"))


def build(signals: list[dict], screen: dict | None, prices: dict[str, pd.DataFrame], index: pd.Series, cal, now: datetime,
          currency: str = "₹", reviews: dict | None = None, told=lambda key: False) -> dict:
    """Every open signal, and those closed in the last KEEP_DAYS days. `told` as in alerts()."""
    rows = {r["symbol"]: r for r in (screen or {}).get("rows") or []}
    closes, groups = closes_frame(prices), groups_of(list(rows.values()))
    idx = index.copy()
    idx.index = [ts.date() if hasattr(ts, "date") else ts for ts in idx.index]
    today = now.date()
    out = []
    for s in signals:
        if s.get("exit_date") and date.fromisoformat(s["exit_date"]) < today - timedelta(days=KEEP_DAYS):
            continue
        sym, row = s["symbol"], rows.get(s["symbol"])
        last = _n((row or {}).get("price"))
        if last is None and sym in closes and closes[sym].notna().any():
            last = float(closes[sym].dropna().iloc[-1])
        entry_d, end_d = date.fromisoformat(s["entry_date"]), date.fromisoformat(s["exit_date"]) if s.get("exit_date") else today
        px = _n(s.get("exit")) if s.get("outcome") else last
        entry, ranked = entry_now(s, (prices or {}).get(sym)), s.get("signal") in RANKED
        total = None if px is None or not entry else px / entry - 1
        idx_now = _n(s.get("index_exit")) if s.get("outcome") else (float(idx.dropna().iloc[-1]) if idx.notna().any() else None)
        market = None if idx_now is None or not s.get("index_entry") else idx_now / s["index_entry"] - 1
        gm, im = group_move(closes, groups, sym, entry_d, end_d), index_move(idx, entry_d, end_d)
        group = None if gm is None or im is None else gm - im
        due = date.fromisoformat(s["due_date"]) if s.get("due_date") else None
        left = None if due is None else 0 if due <= today else sum(1 for d in cal.next_trading_days(today, 90) if d <= due)
        act, text, why = ranked_action(s, row, reviews, cal, now) if ranked else action(s, row, last, left or 0, currency, told(exit_key(s.get("market"), s.get("id"), "gone")))
        pc = lambda x: None if x is None else round(100 * x, 2)
        out.append({
            "id": s.get("id"), "symbol": sym, "name": (row or {}).get("name"), "segment": (row or {}).get("segment"), "group": groups.get(sym),
            "signal": s.get("signal"), "ranked": ranked, "entry_date": s["entry_date"], "entry": entry, "stop": s.get("stop"), "target": s.get("target"),
            "due_date": s.get("due_date"), "sessions_left": left, "status": s.get("outcome") or "open", "exit_date": s.get("exit_date"),
            "exit": s.get("exit"), "price": last, "return_pct": pc(total), "market_pct": pc(market), "group_pct": pc(group),
            "own_pct": pc(None if total is None or market is None else total - market - (group or 0.0)),
            "since_exit_pct": pc(None if not s.get("exit") or last is None else last / s["exit"] - 1) if s.get("outcome") else None,
            "now_signal": (row or {}).get("signal"), "now_rank": (row or {}).get("score"), "action": act, "why": why, "text": text,
        })
    order = {"exit": 0, "watch": 1, "hold": 2, "closed": 3}
    out.sort(key=lambda x: (order[x["action"]], -(date.fromisoformat(x["exit_date"] or x["entry_date"]).toordinal())))
    return {"generated_at": now.isoformat(), "signals": out}


SELL = {"stop": "stop hit, sell", "target": "target reached, sell", "gone": "reason gone, sell", "rank": "out of the top 30%, sell",
        "time": "last day of its plan, sell by the close"}
SOLD = {"stop": "its stop was hit", "target": "target reached", "rank": "out of the top 30%, sold at today's open", "time": "time limit reached, close it",
        "withdrawn": "no longer a buy, close it"}


def exit_key(market: str | None, signal_id, why: str) -> str:
    """What an alert to sell is remembered by."""
    return f"{market}:exit:{signal_id}:{why}"


def alerts(report: dict | None, m, now: datetime, told=lambda key: False) -> list[tuple]:
    """One push per signal when its plan says exit or has just ended (today's events only).
    `told(key)`: whether that alert has already gone out. The keys of "sell" and "sold"
    are the same, so the second is sent only when there was no time for the first."""
    out = []
    cur = m.currency_symbol
    name = {"IN": "India", "US": "US"}.get(m.id, m.id)
    today = now.date().isoformat()
    for x in (report or {}).get("signals", []):
        selling = x["action"] == "exit"
        why = x["why"] if selling or x["exit_date"] == today else None
        if why not in (SELL if selling else SOLD) or selling and why == "time" and now >= m.cal.session_close(date.fromisoformat(x["due_date"])):
            continue
        key = lambda k: exit_key(m.id, x["id"], k)
        if (other := {"time": "gone", "gone": "time"}.get(why)) and told(key(other)):
            continue  # it has been told to go already; only a stop or a target is news after that
        ret = "" if x["return_pct"] is None else f" ({x['return_pct']:+.1f}% since the signal of {_day(x['entry_date'])})"
        split = ""
        if x["market_pct"] is not None and x["own_pct"] is not None:
            split = f" Of that, the market was {x['market_pct']:+.1f}%"
            split += f", its industry {x['group_pct']:+.1f}% more" if x["group_pct"] is not None else ""
            split += f", the stock itself {x['own_pct']:+.1f}%."
        body = f"Now {_money(x['price'], cur)}{ret}. {x['text']}{split}" if selling else f"Out at {_money(x['exit'], cur)}{ret}.{' ' + x['text'] if why == 'rank' else ''}{split}"
        out.append((key(why), "exit", f"{name} {x['symbol']}: {(SELL if selling else SOLD)[why]}", body, "high" if selling or why == "rank" else "default",
                    {"symbol": x["symbol"], "market": m.id, "view": "followup"}))
    return out


def closes_payload(prices: dict[str, pd.DataFrame], index: pd.Series, rows: list[dict], n: int = CLOSES) -> dict:
    """Compact closes for the browser's "stock you own" check (nothing typed there leaves the page)."""
    f = closes_frame(prices, n)
    idx = index.copy()
    idx.index = [ts.date() if hasattr(ts, "date") else ts for ts in idx.index]
    idx = idx[~idx.index.duplicated(keep="last")].reindex(f.index).ffill()
    r = lambda v: None if not np.isfinite(v) else round(float(v), 2 if v < 1000 else 1)
    return {"dates": [d.isoformat() for d in f.index], "index": [r(v) for v in idx.to_numpy(float)],
            "groups": groups_of(rows), "closes": {s: [r(v) for v in f[s].to_numpy(float)] for s in f}}
