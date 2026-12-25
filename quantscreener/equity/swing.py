"""Dips in strong stocks: names near the top of the ranking after a few sharp
down days, for a short trade back up.

This is the "buy the dip, sell the bounce" idea in the one form that held up on
NSE's files since 2012: rank above 80, RSI(2) under 10, bought at the next
open, sold at the first close above the 10-day average or after 10 sessions.
It wins often and earns little (evidence.json, "dips"). The earlier version of
this page, which fitted a buy and a sell level to each stock's own past year,
failed on years it hadn't seen: 31-37% of its trades won, not the 58% shown.
"""
from __future__ import annotations

import pandas as pd

from . import ranking as rk

MIN_RANK, MAX_RSI2, AVERAGE, HOLD = 80, 10, 10, 10


def build(screen: dict | None, prices: dict[str, pd.DataFrame] | None) -> dict:
    """Today's list: what closed the last session in a dip, highest rank first."""
    screen, out = screen or {}, []
    rows = [r for r in screen.get("rows") or [] if (r.get("score") or 0) > MIN_RANK and screen.get("rated")]
    as_of = (screen.get("ranking") or {}).get("as_of")
    for r in rows:
        if r.get("rsi2") is None or r["rsi2"] >= MAX_RSI2:
            continue
        df = (prices or {}).get(r["symbol"])
        c = None if df is None else df["close"][[ts.date().isoformat() <= as_of for ts in df.index]].dropna().tail(AVERAGE)
        avg = float(c.mean()) if c is not None and len(c) == AVERAGE else None
        out.append({**{k: r.get(k) for k in ("symbol", "name", "segment", "industry", "price", "score", "signal", "gate_note", "cautions", "rsi2", "year_pct", "from_high_pct",
                                             "ret_5", "earnings_date", "earnings_in_sessions")},
                    "exit_above": None if avg is None else round(avg, 2), "to_exit_pct": None if avg is None or not r.get("price") else round(100 * (avg / r["price"] - 1), 2)})
    ev = rk.evidence()
    return {"generated_at": screen.get("generated_at"), "as_of": as_of, "considered": len(rows), "setups": sorted(out, key=lambda x: -x["score"]),
            "tested": ev.get("dips"), "waiting": ev.get("waiting"), "rules": {"min_rank": MIN_RANK, "max_rsi2": MAX_RSI2, "average": AVERAGE, "hold_sessions": HOLD}}
