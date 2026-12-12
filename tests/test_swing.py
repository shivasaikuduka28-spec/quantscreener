import numpy as np
import pandas as pd

from quantscreener.equity import swing


def _swinging(n=320, amp=0.06, period=12, seed=0):
    """A stock oscillating around a gentle uptrend."""
    rng = np.random.default_rng(seed)
    t = np.arange(n)
    c = 100 * np.exp(0.0005 * t) * (1 + amp * np.sin(2 * np.pi * t / period)) * np.exp(rng.normal(0, 0.003, n))
    o = np.r_[c[0], c[:-1]]
    hi, lo = np.maximum(o, c) * 1.006, np.minimum(o, c) * 0.994
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c}, index=idx)


def _trending(n=320):
    c = 100 * np.exp(0.004 * np.arange(n))
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"open": c / 1.002, "high": c * 1.003, "low": c / 1.004, "close": c}, index=idx)


def test_replay_finds_the_swings_and_a_straight_line_has_none():
    h = swing.replay(_swinging())
    assert h["trades"] >= 8 and h["win_rate"] > 0.7 and h["avg_return_pct"] > 1
    assert swing.replay(_trending())["trades"] == 0


def test_a_gap_through_the_stop_is_not_a_trade_and_a_crash_is_a_stop():
    df = _swinging(n=80)
    ch = swing.channel(df)
    i = len(df) - 5
    crash = df.copy()
    lvl = ch["stop"].iloc[i - 1]
    crash.iloc[i, :] = [lvl * 0.9, lvl * 0.92, lvl * 0.88, lvl * 0.9]
    tail = swing.replay(crash.iloc[: i + 1], lookback=3)
    assert tail["trades"] == 0  # opened below the stop: skipped


def test_touch_probability():
    assert swing.touch_probability(100, 101, 0.02) == 1.0
    near, far = swing.touch_probability(100, 99, 0.02), swing.touch_probability(100, 90, 0.02)
    assert 0.5 < near < 1 and far < 0.05


def _row(sym, **kw):
    base = {"symbol": sym, "signal": "Buy candidate", "score": 70, "p_up_10d": 0.6, "upside_pct": 15,
            "sma200_dist": 0.05, "earnings_in_sessions": None, "valuation_flag": None, "target_10d": None}
    return {**base, **kw}


def test_build_lists_only_strong_signals_that_swing():
    prices = {"SWING": _swinging(), "LINE": _trending(), "WEAK": _swinging(seed=1), "SOON": _swinging(seed=2)}
    rows = [_row("SWING"), _row("LINE"), _row("WEAK", signal="Hold / watch"), _row("SOON", earnings_in_sessions=4)]
    out = swing.build({"rows": rows, "generated_at": "x"}, prices, cost=0.0025)
    assert out["considered"] == 2
    (x,) = out["setups"]
    assert x["symbol"] == "SWING" and x["stop"] < x["buy_at"] < x["sell_at"]
    assert x["swing_pct"] >= swing.MIN_SWING_PCT and x["history"]["trades"] >= swing.MIN_TRADES
