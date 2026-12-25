"""The dip-and-rebound rule the Swing tab used until December 2026, kept so that
events.py can repeat the test it failed (31-37% of trades won, not the 55-60%
its own past-year replays showed).

Swing trades: strong-signal stocks that also swing enough to trade the
swings, buying a dip and selling the rebound.

Levels come from the stock's own swings around its 20-day average (EMA20):
how far below and above that average it has typically travelled over the
last 120 sessions.

    buy at   EMA20 x (1 + the 15th percentile of that distance)   a dip it often makes
    sell at  EMA20 x (1 + the 85th percentile)                      a rebound it often makes
             (or the 10-session target, whichever is nearer)
    stop     below the 2nd percentile and half a daily range (ATR) under the buy

Each stock's own last year is replayed with exactly that rule: whenever the
day's low reached the buy level set the evening before, buy there (or at the
open on a gap down), then sell at the sell level or the stop, or after 10
sessions at the close. A day that touched both counts as the stop. Only stocks
whose history shows the rule working, with enough trades, are listed. The test
is in-sample per stock and does not prove the future; it shows that the stock
has been swinging this way, not only drifting.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from quantscreener.features import atr

Q_BUY, Q_SELL, Q_STOP = 0.15, 0.85, 0.02  # percentiles of the distance from EMA20
WINDOW = 120         # sessions of swings the levels are read from
HOLD = 10            # sessions a swing may take
LOOKBACK = 250       # about a year of sessions
TOUCH_SESSIONS = 5   # horizon for "chance the dip comes"
BUY = ("Strong buy candidate", "Buy candidate")
BAD_FLAGS = ("unexplained_shock", "structural_hit")
MIN_TRADES, MIN_WIN = 4, 0.55
MIN_SWING_PCT = 3.0  # buy-to-sell gap worth the costs
MAX_LISTED = 12


def channel(df: pd.DataFrame) -> pd.DataFrame:
    """Levels known at each close (only past data is used)."""
    c = df["close"].astype(float)
    ema = c.ewm(span=20, adjust=False).mean()
    a = atr(df)
    dev = c / ema - 1
    roll = dev.rolling(WINDOW, min_periods=60)
    buy = ema * (1 + roll.quantile(Q_BUY))
    sell = ema * (1 + roll.quantile(Q_SELL))
    stop = np.minimum(ema * (1 + roll.quantile(Q_STOP)), buy - 0.5 * a) - 0.5 * a
    return pd.DataFrame({"ema": ema, "atr": a, "buy": buy, "sell": sell, "stop": stop}, index=df.index)


def walk(o, h, lo, c, b, s, st, start: int, end: int, cost: float = 0.0, hold: int = HOLD) -> list[dict]:
    """Trades of the rule entered in bars start..end-1, one position at a time;
    b, s and st are the buy, sell and stop levels set at each close."""
    n = len(c)
    trades, i = [], start
    while i < end:
        lv_b, lv_s, lv_st = b[i - 1], s[i - 1], st[i - 1]  # set at the previous close
        if not (np.isfinite(lv_b) and lo[i] <= lv_b):
            i += 1
            continue
        entry = min(o[i], lv_b)
        if entry <= lv_st:  # gapped through the stop: no trade
            i += 1
            continue
        out = None
        for j in range(i, min(n, i + hold)):
            if lo[j] <= lv_st:  # on the entry day too: assume the low came after the fill
                out = (j, lv_st if j == i else min(lv_st, o[j]), "stop")
            elif j > i and h[j] >= lv_s:  # the entry day's high may have come before the dip
                out = (j, max(lv_s, o[j]), "target")
            if out:
                break
        if out is None:
            if i + hold > n:
                break  # still open: not counted
            j = i + hold - 1
            out = (j, c[j], "time")
        j, px, how = out
        trades.append({"at": i, "ret": px / entry - 1 - cost, "days": j - i + 1, "how": how})
        i = j + 1
    return trades


def replay(df: pd.DataFrame, cost: float = 0.0, lookback: int = LOOKBACK, hold: int = HOLD) -> dict:
    """Trade the channel over the last `lookback` sessions."""
    ch = channel(df)
    n = len(df)
    trades = walk(*(df[k].to_numpy(float) for k in ("open", "high", "low", "close")), *(ch[k].to_numpy() for k in ("buy", "sell", "stop")),
                  max(21, n - lookback), n, cost, hold)
    return summary(trades)


def summary(trades: list[dict]) -> dict:
    rets = [t["ret"] for t in trades]
    return {
        "trades": len(trades),
        "win_rate": round(sum(r > 0 for r in rets) / len(rets), 3) if rets else None,
        "target_rate": round(sum(t["how"] == "target" for t in trades) / len(trades), 3) if trades else None,
        "avg_return_pct": round(100 * float(np.mean(rets)), 2) if rets else None,
        "avg_days": round(float(np.mean([t["days"] for t in trades])), 1) if trades else None,
        "worst_pct": round(100 * min(rets), 2) if rets else None,
    }


def touch_probability(price: float, level: float, sigma_daily: float, sessions: int = TOUCH_SESSIONS) -> float:
    """Chance a driftless random walk with this daily volatility falls to
    `level` within `sessions` (reflection principle)."""
    if price <= level:
        return 1.0
    if not sigma_daily or not math.isfinite(sigma_daily) or sigma_daily <= 0:
        return 0.0
    d = math.log(price / level) / (sigma_daily * math.sqrt(sessions))
    return float(min(1.0, 2 * (1 - 0.5 * (1 + math.erf(d / math.sqrt(2))))))


def strong(r: dict) -> bool:
    """Every signal lined up: a buy rating, a news check that didn't flag it,
    the model's odds and the fair value on the upside, an uptrend, and no
    results inside the swing window."""
    e = r.get("earnings_in_sessions")
    return (r.get("signal") in BUY and r.get("valuation_flag") not in BAD_FLAGS
            and (r.get("p_up_10d") or 0) >= 0.5 and (r.get("upside_pct") or 0) > 0
            and (r.get("sma200_dist") or 0) > 0 and (e is None or e > HOLD))


def build(screen: dict | None, prices: dict[str, pd.DataFrame], cost: float = 0.0) -> dict:
    rows = (screen or {}).get("rows") or []
    out, considered = [], 0
    for r in rows:
        if not strong(r):
            continue
        df = prices.get(r["symbol"])
        if df is None or len(df) < 60:
            continue
        considered += 1
        ch = channel(df).iloc[-1]
        price = float(df["close"].iloc[-1])
        buy, sell, stop = float(ch["buy"]), float(ch["sell"]), float(ch["stop"])
        tgt = r.get("target_10d")
        if tgt and math.isfinite(tgt) and buy < tgt < sell:
            sell = float(tgt)  # don't ask for more than the 10-session target
        swing_pct = 100 * (sell / buy - 1)
        if swing_pct < MIN_SWING_PCT or not (stop < buy < sell):
            continue
        hist = replay(df, cost)
        if hist["trades"] < MIN_TRADES or (hist["win_rate"] or 0) < MIN_WIN or (hist["avg_return_pct"] or 0) <= 0:
            continue
        sig = float(np.log(df["close"].astype(float)).diff().tail(20).std())
        out.append({
            "symbol": r["symbol"], "name": r.get("name"), "segment": r.get("segment"), "sector": r.get("sector"),
            "signal": r.get("signal"), "score": r.get("score"), "price": price,
            "buy_at": round(buy, 2), "sell_at": round(sell, 2), "stop": round(stop, 2),
            "to_buy_pct": round(100 * (buy / price - 1), 2), "swing_pct": round(swing_pct, 2),
            "risk_pct": round(100 * (1 - stop / buy), 2), "reward_risk": round((sell - buy) / (buy - stop), 2),
            "atr_pct": round(100 * float(ch["atr"]) / price, 2),
            "p_touch_5d": round(touch_probability(price, buy, sig), 3),
            "in_zone": price <= buy * 1.005,
            "fair_value": r.get("fair_value"), "upside_pct": r.get("upside_pct"), "p_up_10d": r.get("p_up_10d"),
            "history": hist,
        })
    # most reliable swingers first: average gain per past trade, then win rate
    out.sort(key=lambda x: (-(x["history"]["avg_return_pct"] or 0), -(x["history"]["win_rate"] or 0)))
    return {"generated_at": (screen or {}).get("generated_at"), "considered": considered,
            "setups": out[:MAX_LISTED],
            "rules": {"q_buy": Q_BUY, "q_sell": Q_SELL, "q_stop": Q_STOP, "window": WINDOW, "hold": HOLD, "lookback": LOOKBACK,
                      "min_trades": MIN_TRADES, "min_win": MIN_WIN, "min_swing_pct": MIN_SWING_PCT,
                      "touch_sessions": TOUCH_SESSIONS, "cost_round_trip": cost}}
