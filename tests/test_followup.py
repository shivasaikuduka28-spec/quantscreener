"""Every published signal is followed: where it stands, why it moved, what to do."""
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quantscreener import followup as fu
from quantscreener.markets import get_markets
from quantscreener.config import Settings


@pytest.fixture(scope="module")
def m():
    return get_markets(Settings(synthetic=True, universe="nifty50"), "IN")["IN"]


def world(m):
    """Banks fall 6% while the market falls 2%; BANK0 falls 8%."""
    days = [d for d in pd.bdate_range("2026-11-02", "2026-12-15") if m.cal.is_trading_day(d.date())]
    ix = pd.DatetimeIndex(days).tz_localize("Asia/Kolkata")
    n, k = len(ix), 6  # the fall happens over the last k sessions

    def path(p0, total):
        c = np.full(n, float(p0))
        c[-k:] = p0 * (1 + total) ** (np.arange(1, k + 1) / k)
        return pd.DataFrame({"open": c, "high": c * 1.001, "low": c * 0.999, "close": c, "volume": 1e6}, index=ix)
    prices = {"BANK0": path(1000, -.08), **{f"BANK{i}": path(500 + i, -.06) for i in range(1, 7)}, **{f"IT{i}": path(300 + i, .01) for i in range(6)}}
    rows = [{"symbol": s, "industry": "Banks - Regional" if s.startswith("BANK") else "IT Services", "sector": "x", "signal": "Hold / watch",
             "price": float(p["close"].iloc[-1]), "name": s} for s, p in prices.items()]
    index = path(25000, -.02)["close"]
    return prices, rows, index, ix


def sig(ix, k=6, **kw):
    e = ix[-k - 1].date().isoformat()
    return {"id": 1, "symbol": "BANK0", "signal": "Buy candidate", "entry_date": e, "entry": 1000.0, "stop": 900.0, "target": 1100.0,
            "due_date": "2026-12-18", "index_entry": 25000.0, "outcome": None, **kw}


def test_the_move_is_split_into_parts_that_add_up(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)
    x = fu.build([sig(ix)], {"rows": rows}, prices, index, m.cal, now)["signals"][0]
    assert x["return_pct"] == pytest.approx(-8.0, abs=.01) and x["market_pct"] == pytest.approx(-2.0, abs=.01)
    assert x["group_pct"] == pytest.approx(-4.0, abs=.05) and x["own_pct"] == pytest.approx(-2.0, abs=.05)
    assert x["return_pct"] == pytest.approx(x["market_pct"] + x["group_pct"] + x["own_pct"], abs=.02)
    assert x["action"] == "watch" and "don't add" in x["text"] and x["sessions_left"] == 4  # 15, 16, 17, 18 December


def test_what_to_do(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)

    def one(s, **row):
        rs = [{**r, **row} if r["symbol"] == "BANK0" else r for r in rows]
        rep = fu.build([s], {"rows": rs}, prices, index, m.cal, now)
        return rep["signals"][0], fu.alerts(rep, m, now)
    x, a = one(sig(ix, stop=930.0))
    assert x["action"] == "exit" and len(a) == 1 and a[0][1] == "exit" and a[0][4] == "high" and "stop hit" in a[0][2]
    assert "market was -2.0%" in a[0][3] and "industry -4.0% more" in a[0][3]
    x, a = one(sig(ix), signal="Buy candidate")
    assert x["action"] == "hold" and not a
    x, a = one(sig(ix), signal="Avoid")
    assert x["action"] == "exit" and "Don't wait" in x["text"] and a[0][0].endswith(":gone")
    done = sig(ix, outcome="time", exit_date=ix[-1].date().isoformat(), exit=920.0, index_exit=24500.0)
    x, a = one(done)
    assert x["action"] == "closed" and "time limit" in x["text"] and len(a) == 1
    x, a = one({**done, "exit_date": ix[-3].date().isoformat()})
    assert not a and x["since_exit_pct"] is not None  # old news is not pushed again
    long_ago = {**done, "entry_date": "2026-09-01", "exit_date": "2026-09-15"}
    assert not fu.build([long_ago], {"rows": rows}, prices, index, m.cal, now)["signals"]


def test_missing_data_does_not_break_the_page(m):
    prices, rows, index, ix = world(m)
    now = datetime.combine(ix[-1].date(), datetime.min.time(), m.cal.tz) + timedelta(hours=12)
    x = fu.build([sig(ix, symbol="GONE", stop=None, target=None)], None, {}, index, m.cal, now)["signals"][0]
    assert x["price"] is None and x["return_pct"] is None and x["action"] == "hold"


def test_closes_payload_is_compact_and_aligned(m):
    prices, rows, index, ix = world(m)
    c = fu.closes_payload(prices, index, rows, n=10)
    assert len(c["dates"]) == len(c["index"]) == len(c["closes"]["BANK0"]) == 10
    assert c["groups"]["BANK0"] == "Banks - Regional" and c["closes"]["BANK0"][-1] == 920.0
