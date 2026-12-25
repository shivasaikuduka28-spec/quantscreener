"""The weekly rule of the model portfolio, and the live book that runs it."""
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantscreener import alerts
from quantscreener import book as bk
from quantscreener.config import Settings
from quantscreener.data.base import IST, NSE
from quantscreener.markets import get_markets
from quantscreener.storage import Store


def test_first_review_fills_the_book_best_first():
    rank = np.linspace(0.01, 1.0, 100)
    group = [f"I{j % 25}" for j in range(100)]
    sell, buy = bk.decide(rank, [], group)
    assert sell == [] and buy == list(range(99, 79, -1))  # 20 names, best first


def test_keeps_what_still_ranks_and_replaces_the_rest():
    rank = np.linspace(0.01, 1.0, 100)
    group = [f"I{j}" for j in range(100)]
    held = [99, 75, 70, 40, 5]        # ranks 1.00, 0.76, 0.71, 0.41, 0.06
    sell, buy = bk.decide(rank, held, group, n=5)
    assert sell == [40, 5] and buy == [98, 97]
    rank[75] = np.nan                 # left the list: sold
    assert 75 in bk.decide(rank, held, group, n=5)[0]


def test_no_industry_fills_the_book():
    """Eight banks at the top are one bet, not eight."""
    rank = np.linspace(0.01, 1.0, 100)
    group = ["Banks" if j >= 92 else f"I{j}" for j in range(100)]
    _, buy = bk.decide(rank, [], group)
    assert [j for j in buy if j >= 92] == [99, 98, 97] and len(buy) == 20
    # one already held counts towards the limit
    _, buy = bk.decide(rank, [92], group)
    assert [j for j in buy if j >= 92] == [99, 98]


def test_nothing_is_bought_below_the_line():
    """With too few stocks good enough, the rest stays in cash."""
    rank = np.array([0.95, 0.9, 0.7, 0.6, np.nan])
    sell, buy = bk.decide(rank, [], list("abcde"))
    assert buy == [0, 1]
    blocked = np.array([True, False, False, False, False])
    assert bk.decide(rank, [], list("abcde"), blocked=blocked)[1] == [1]


# ---------------------------------------------------------------- live
def india():
    return get_markets(Settings(synthetic=True, universe="nifty50"), "IN")["IN"]


def days_from(start: date, n: int) -> list[date]:
    return NSE.next_trading_days(start, n, include_start=True)


def test_the_calendar_of_the_weekly_review():
    # Friday 25 December 2026 is a holiday: the week ends on Thursday
    assert bk.week_end(NSE, date(2026, 12, 25)) == date(2026, 12, 24)
    assert bk.week_end(NSE, date(2026, 12, 23)) == date(2026, 12, 18)
    at = lambda d, h, m=0: datetime(2026, 12, d, h, m, tzinfo=IST)
    assert bk.next_open(NSE, at(25, 12)) == date(2026, 12, 28) and bk.next_open(NSE, at(28, 8)) == date(2026, 12, 28)
    assert bk.next_open(NSE, at(28, 9, 15)) == date(2026, 12, 29)
    assert bk.next_review(NSE, at(22, 12)) == date(2026, 12, 24) and bk.next_review(NSE, at(24, 16)) == date(2027, 1, 1)


def world(n=60, t=190, seed=0, start=date(2026, 3, 2)):
    rng = np.random.default_rng(seed)
    days = days_from(start, t)
    r = rng.normal(0.0005, 0.02, (t, n))
    c = 100 * np.exp(np.cumsum(r, 0))
    o = np.vstack([c[:1], c[:-1]]) * np.exp(rng.normal(0, 0.006, (t, n)))
    slow = pd.DataFrame(rng.normal(size=(t, n))).ewm(halflife=25).mean().to_numpy()
    rank = pd.DataFrame(slow).rank(axis=1, pct=True).to_numpy()
    return days, o, c, rank


def frames(days, o, c, upto: int, closed: bool = True) -> dict[str, pd.DataFrame]:
    """What the app sees: daily bars up to a session (while it runs, its open is known)."""
    ix = pd.DatetimeIndex([datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST) for d in days[:upto + 1]])
    out = {}
    for j in range(o.shape[1]):
        cl = c[:upto + 1, j].copy()
        if not closed:
            cl[-1] = o[upto, j]
        out[f"S{j:02d}"] = pd.DataFrame({"open": o[:upto + 1, j], "close": cl}, index=ix)
    return out


def run_live(tmp_path, days, o, c, rank, group, start: int, stop: int, name="a", skip=lambda t: False):
    m, store = india(), Store(str(tmp_path / f"{name}.db"))
    names = [f"S{j:02d}" for j in range(o.shape[1])]
    groups = dict(zip(names, group))
    for t in range(start, stop):
        d = days[t]
        ranking = lambda i: {"as_of": days[i].isoformat(), "source": "test", "rows": {s: {"rank": 100 * rank[i, j]} for j, s in enumerate(names)}}
        if skip(t):
            continue
        # a new object each time, as each refresh on GitHub Actions is a new process
        if t > start:
            bk.Book(store, m).step(ranking(t - 1), frames(days, o, c, t, closed=False), groups, datetime(d.year, d.month, d.day, 9, 40, tzinfo=IST))
        b = bk.Book(store, m)
        b.step(ranking(t), frames(days, o, c, t), groups, datetime(d.year, d.month, d.day, 20, 0, tzinfo=IST))
    return b


def test_the_live_book_earns_what_the_tested_book_earns(tmp_path):
    """Day by day through the store against the study's simulation of the same prices and ranks."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "research"))
    import strategy
    days, o, c, rank = world()
    group = [f"I{j % 12}" for j in range(o.shape[1])]
    start = 20
    reviews = [t for t in range(start, len(days) - 1) if bk.week_end(NSE, days[t]) == days[t]]
    nav, trades = strategy.book(rank[reviews], np.array(reviews), (o, np.maximum(o, c), np.minimum(o, c), c), group)
    b = run_live(tmp_path, days, o, c, rank, group, reviews[1], len(days))  # the study first buys after its second review
    rows = b.state()["nav"]
    want = pd.Series(nav, index=days).loc[days[reviews[1]]:]
    got = pd.Series([r[1] for r in rows], index=[date.fromisoformat(r[0]) for r in rows])
    assert list(got.index) == list(want.index)
    assert np.allclose(got.to_numpy(), want.to_numpy(), atol=2e-5)
    closed = [x for x in trades if x[4] != "open"]
    assert len(closed) == len(b.state()["trades"]) > 20
    assert np.allclose(sorted(100 * x[3] for x in closed), sorted(x["return_pct"] for x in b.state()["trades"]), atol=0.011)


def test_a_missed_week_is_caught_up(tmp_path):
    """Refreshes that stop for a few days change the timing of a review, not the arithmetic."""
    days, o, c, rank = world(seed=2, t=60)
    group = [f"I{j % 12}" for j in range(o.shape[1])]
    b = run_live(tmp_path, days, o, c, rank, group, 10, 60, skip=lambda t: 25 <= t < 33)
    s = b.state()
    assert [r[0] for r in s["nav"]] == [d.isoformat() for d in days[days.index(date.fromisoformat(s["nav"][0][0])):]]
    assert len(s["holdings"]) >= 15  # 18 of the 60 stocks can rank in the top 30%


def test_splits_and_suspensions(tmp_path):
    """A split re-adjusts the whole price history; a suspended stock is sold when it trades again."""
    days, o, c, rank = world(seed=4, t=40)
    m, names = india(), [f"S{j:02d}" for j in range(60)]
    groups = {s: s for s in names}
    now = lambda t, h, mi=0: datetime(days[t].year, days[t].month, days[t].day, h, mi, tzinfo=IST)
    first = next(t for t in range(5, 20) if bk.week_end(NSE, days[t]) == days[t])
    row = lambda t, **kw: {"as_of": days[t].isoformat(), "rows": {s: {"rank": 99.0 - j} | kw.get(s, {}) for j, s in enumerate(names)}}
    b = bk.Book(Store(str(tmp_path / "s.db")), m)
    orders = b.step(row(first), frames(days, o, c, first), groups, now(first, 20))
    assert orders["first"] and orders["for"] == days[first + 1].isoformat() and [x["symbol"] for x in orders["buy"]][:2] == ["S00", "S01"]
    (key, kind, title, body, *_), = alerts.portfolio_alerts(orders, m, now(first, 20))
    assert key == f"IN:portfolio:{orders['for']}" and "20 to buy" in title and "S00" in body
    t = first + 1
    assert b.step(row(first), frames(days, o, c, t, closed=False), groups, now(t, 9, 30)) is None  # filled at the open, once
    assert len(b.state()["holdings"]) == 20 and b.state()["holdings"]["S00"]["entry"] == pytest.approx(o[t, 0])
    b.step(row(t), frames(days, o, c, t), groups, now(t, 20))
    v = b.state()["holdings"]["S00"]["value"]
    # S00 splits 1:2: every earlier price in the history is halved too
    o2, c2 = o.copy(), c.copy()
    o2[:, 0], c2[:, 0] = o[:, 0] / 2, c[:, 0] / 2
    b.step(row(t + 1), frames(days, o2, c2, t + 1), groups, now(t + 1, 20))
    assert b.state()["holdings"]["S00"]["value"] == pytest.approx(v * c[t + 1, 0] / c[t, 0])
    # S01 falls to rank 40 at the next review and stops trading for three sessions
    r2 = next(x for x in range(t + 1, 30) if bk.week_end(NSE, days[x]) == days[x])
    held = lambda t_: {k: (v if k != "S01" else v.drop(v.index[r2 + 1:])) for k, v in frames(days, o2, c2, t_).items()}
    o3 = b.step(row(r2, S01={"rank": 40.0}), frames(days, o2, c2, r2), groups, now(r2, 20))
    assert [x["symbol"] for x in o3["sell"]] == ["S01"] and [x["symbol"] for x in o3["buy"]] == ["S20"]
    rep = b.report([{"symbol": "S01", "score": 40.0, "price": c2[r2, 1]}], now(r2, 21))
    assert next(h for h in rep["holdings"] if h["symbol"] == "S01")["plan"].startswith("sell at the open on")
    for x in range(r2 + 1, r2 + 4):
        b.step(row(r2, S01={"rank": 40.0}), held(x), groups, now(x, 20))
        assert "S01" in b.state()["holdings"]
    b.step(row(r2, S01={"rank": 40.0}), frames(days, o2, c2, r2 + 4), groups, now(r2 + 4, 20))
    s = b.state()
    assert "S01" not in s["holdings"] and s["trades"][0]["symbol"] == "S01" and s["trades"][0]["exit"] == pytest.approx(o2[r2 + 4, 1])
    rep = b.report([{"symbol": f"S{j:02d}", "score": 99.0 - j, "price": c2[r2 + 4, j]} for j in range(60)], now(r2 + 4, 21))
    assert rep["stats"]["trades"] == 1 and rep["curve"]["dates"][0] == days[first].isoformat() and rep["curve"]["book"][0] == 100.0
    assert sum(h["weight_pct"] for h in rep["holdings"]) + rep["stats"]["cash_pct"] == pytest.approx(100, abs=1)


def test_stocks_with_a_reason_to_wait_are_passed_over_and_named(tmp_path):
    days, o, c, _ = world(seed=5, t=30)
    names = [f"S{j:02d}" for j in range(60)]
    first = next(t for t in range(5, 20) if bk.week_end(NSE, days[t]) == days[t])
    rows = {s: {"rank": 99.0 - j} for j, s in enumerate(names)}
    rows["S03"]["fell"] = {"date": days[first - 2].isoformat(), "pct": -14.0}
    groups = {s: "Banks" if j < 5 else s for j, s in enumerate(names)}
    now = datetime(days[first].year, days[first].month, days[first].day, 20, 0, tzinfo=IST)
    orders = bk.Book(Store(str(tmp_path / "w.db")), india()).step({"as_of": days[first].isoformat(), "rows": rows}, frames(days, o, c, first), groups, now)
    buys = [x["symbol"] for x in orders["buy"]]
    assert buys[:4] == ["S00", "S01", "S02", "S05"] and len(buys) == 20
    why = {x["symbol"]: x["why"] for x in orders["passed_over"]}
    assert "fell 14%" in why["S03"] and "already 3" in why["S04"]
    assert bk.Book(Store(str(tmp_path / "x.db")), india()).step(None, {}, {}, now + timedelta(days=1)) is None
