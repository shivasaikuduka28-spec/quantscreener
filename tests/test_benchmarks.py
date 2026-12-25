"""Comparison forecasts: Kalshi buckets, implied ranges, fair scoring."""
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quantscreener import benchmarks as bm
from quantscreener.data.base import NSE, NYSE
from quantscreener.options.analytics import bs_price
from quantscreener.options.bhavcopy import atm_ivs
from quantscreener.storage import Store


def _kalshi_markets(center=6800.0, width=25.0, sd=40.0, dollars=False):
    from scipy.stats import norm
    edges = np.arange(center - 8 * width, center + 8 * width + 1, width)
    out = [{"strike_type": "less", "cap_strike": float(edges[0])}]
    out += [{"strike_type": "between", "floor_strike": float(a), "cap_strike": float(b) - 0.0001}
            for a, b in zip(edges[:-1], edges[1:])]
    out += [{"strike_type": "greater", "floor_strike": float(edges[-1])}]
    for m in out:
        lo = m.get("floor_strike", -np.inf)
        hi = m.get("cap_strike", np.inf)
        p = norm.cdf(hi, center, sd) - norm.cdf(lo, center, sd)
        bid, ask = max(p - 0.01, 0), min(p + 0.01, 1)
        if dollars:
            m.update({"yes_bid_dollars": f"{bid:.4f}", "yes_ask_dollars": f"{ask:.4f}"})
        else:
            m.update({"yes_bid": round(100 * bid), "yes_ask": round(100 * ask), "last_price": round(100 * p)})
    return out


@pytest.mark.parametrize("dollars", [False, True])
def test_kalshi_buckets_give_the_crowds_quantiles(dollars):
    d = bm.kalshi_distribution(_kalshi_markets(dollars=dollars), spot=6780.0)
    assert abs(d["q50"] - 6800) < 6
    assert abs((d["q95"] - d["q05"]) - 2 * 1.645 * 40) < 20
    assert 0.6 < d["p_up"] < 0.75  # spot is half a standard deviation below the crowd's median


def test_kalshi_rejects_a_thin_book_and_reads_event_dates():
    assert bm.kalshi_distribution(_kalshi_markets()[:3], 6800) is None
    assert bm.kalshi_event_date("KXINX-26DEC08H1600") == date(2026, 12, 8)
    assert bm.kalshi_event_date("KXINX-26DEC08H1200") is None  # an intraday event, not the close
    assert bm.kalshi_event_date("KXNASDAQ100-27JAN05") == date(2027, 1, 5)


def test_sessions_until_counts_what_is_left_of_today():
    tz = NYSE.tz
    mid = datetime(2026, 12, 8, 12, 45, tzinfo=tz)  # halfway through a Tuesday
    assert abs(bm.sessions_until(NYSE, mid, date(2026, 12, 8)) - 0.5) < 0.01
    assert abs(bm.sessions_until(NYSE, mid, date(2026, 12, 9)) - 1.5) < 0.01
    pre = datetime(2026, 12, 8, 8, 0, tzinfo=tz)
    assert abs(bm.sessions_until(NYSE, pre, date(2026, 12, 8)) - 1.0) < 0.01
    after = datetime(2026, 12, 8, 17, 0, tzinfo=tz)
    assert abs(bm.sessions_until(NYSE, after, date(2026, 12, 9)) - 1.0) < 0.01


def test_lognormal_band_matches_volatility():
    q = bm.lognormal(100.0, 0.02)
    assert q["q50"] == 100.0 and abs(np.log(q["q95"] / 100) - 1.645 * 0.02) < 1e-3


def _row(src, target, made, q50, width, p_up, y, spot=100.0):
    return {"symbol": "^X", "source": src, "horizon": "daily", "target": target, "made_at": made, "spot": spot,
            "q05": q50 - 1.645 * width, "q25": q50 - 0.674 * width, "q50": q50, "q75": q50 + 0.674 * width,
            "q95": q50 + 1.645 * width, "p_up": p_up, "realised": y}


def test_scorecard_compares_on_shared_targets_only():
    rows = []
    rng = np.random.default_rng(0)
    for i in range(60):
        day = (date(2026, 9, 1) + timedelta(days=i)).isoformat()
        y = 100 + rng.normal(0, 1)
        made = f"{day}T10:00:00+05:30"
        target = f"{day}T15:30:00+05:30"
        rows.append(_row(None, target, made, 100, 1.0, 0.5, y))          # ours: well calibrated
        rows.append(_row("random_walk", target, made, 100, 3.0, None, y))  # three times too wide
    rows.append(_row("options", "2026-12-01T15:30:00+05:30", "2026-12-01T10:00:00+05:30", 100, 1, None, 100))
    card = {(r["source"]): r for r in bm.scorecard(rows, NSE)}
    assert "options" not in card  # no forecast of ours on that target: not compared
    assert card["ours"]["n"] == 60 and 0.8 < card["ours"]["band90_coverage"] <= 1
    assert card["random_walk"]["band90_coverage"] == 1.0
    assert card["random_walk"]["ours_better_by"] > 0.2


def test_store_keeps_sources_apart(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    q = {"q05": 1, "q25": 2, "q50": 3, "q75": 4, "q95": 5}
    st.log_prediction("2026-12-08T10:00", "2026-12-08T15:30", "^NSEI", "daily", 3, q, 0.5)
    st.log_prediction("2026-12-08T10:00", "2026-12-08T15:30", "^NSEI", "daily", 3, q, None, source="options")
    st.log_prediction("2026-12-08T10:05", "2026-12-08T15:30", "^NSEI", "daily", 3, q, None, source="options")  # same hour
    for r in st.pending_predictions("2026-12-09", "^NSEI"):
        st.score_prediction(r["id"], 3.5)
    assert len(st.scored_predictions("^NSEI")) == 2
    assert st.track_record("^NSEI")["daily"]["n"] == 1  # our own record stays ours


def test_bhavcopy_implied_vols_recover_the_pricing_vol():
    day, exp = date(2026, 12, 7), date(2026, 12, 29)
    t = ((exp - day).days + 0.3) / 365
    rows = []
    for sym, kind, s, iv in (("RELIANCE", "STO", 1250.0, 0.24), ("NIFTY", "IDO", 25600.0, 0.12)):
        step = 10 if kind == "STO" else 50
        for k in np.arange(s - 5 * step, s + 6 * step, step):
            for ty in ("C", "P"):
                rows.append({"symbol": sym, "kind": kind, "expiry": exp, "strike": float(k), "type": ty,
                             "close": bs_price(s, k, t, 0.065, iv, ty), "volume": 10, "underlying": s})
    out = atm_ivs(pd.DataFrame(rows), day)
    assert abs(out["RELIANCE"]["iv"] - 0.24) < 0.002 and out["RELIANCE"]["kind"] == "STO"
    assert abs(out["NIFTY"]["iv"] - 0.12) < 0.002


def test_equity_scorecard_finds_the_source_that_ranked_right():
    rng = np.random.default_rng(1)
    idx = pd.bdate_range("2026-06-01", periods=80)
    syms = [f"S{i}" for i in range(30)]
    drift = {s: rng.normal(0, 0.004) for s in syms}
    prices = {s: pd.DataFrame({"close": 100 * np.exp(np.cumsum(drift[s] + rng.normal(0, 0.01, len(idx))))}, index=idx)
              for s in syms}
    snaps = {}
    for d in idx[:50:5]:
        snaps[d.date().isoformat()] = {s: {"price": float(prices[s]["close"].loc[d]), "rank": 1e4 * drift[s], "pred_ret_10d": -drift[s],
                                           "street_upside_pct": float(rng.normal()), "upside_pct": -drift[s],
                                           "low_10d": float(prices[s]["close"].loc[d]) * 0.9,
                                           "high_10d": float(prices[s]["close"].loc[d]) * 1.1} for s in syms}
    out = bm.equity_scorecard(snaps, prices)
    rk = out["ranking"]
    assert out["snapshots_scored"] == 10
    assert rk["ours"]["mean_ic"] > 0.3 and rk["fair_value"]["mean_ic"] < -0.3 and abs(rk["street"]["mean_ic"]) < 0.25
    assert rk["before"]["mean_ic"] < -0.3  # the model the ranking replaced keeps a record of its own
    assert out["ranges"]["ours"]["coverage90"] > 0.8 and "options" not in out["ranges"]
    assert rk["ours"]["t_stat"] is None  # ten overlapping days are no basis for one: three of them once read "t 17"


def test_labels_are_scored_live_as_they_were_tested():
    """From the open of the day the label was shown to the close 21 sessions after the signal, after costs."""
    idx = pd.bdate_range("2026-06-01", periods=40)
    move = lambda up: pd.DataFrame({"open": 100.0, "close": [100.0 * (1 + up)] * 40}, index=idx)
    prices = {**{f"UP{i}": move(.05) for i in range(20)}, **{f"DN{i}": move(-.03) for i in range(40)}}
    label = lambda s: "Buy list" if s.startswith("UP") else "Avoid"
    snap = lambda **kw: {s: {"price": 100.0, "signal": label(s), "rank": 50.0, **kw} for s in prices}
    snaps = {d.date().isoformat(): snap() for d in idx[:25]}
    out = bm.label_scorecard(snaps, prices)
    assert out["21"]["days"] == 20 and "63" not in out  # the last five have not run their 21 sessions
    up, dn = out["21"]["labels"]["Buy list"], out["21"]["labels"]["Avoid"]
    assert up["n"] == 400 and up["up_pct"] == 100 and up["avg_pct"] == 4.75 and dn["avg_pct"] == -3.25
    assert up["excess_pct"] == round(4.75 - (20 * 4.75 - 40 * 3.25) / 60, 2) and up["tested_up_pct"] == 55.22
    assert bm.label_scorecard({"2026-06-01": {s: {"price": 100, "pred_ret_10d": .1} for s in prices}}, prices) == {}  # from before the labels


def test_street_labels():
    assert bm.street_label(1.3) == "Strong buy" and bm.street_label(2.2) == "Buy" and bm.street_label(3.0) == "Hold"
    assert bm.street_label(None) is None
