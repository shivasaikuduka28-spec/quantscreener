import math

import numpy as np
import pytest

from quantscreener.options.analytics import bs_greeks, bs_price, chain_summary, implied_vol, max_pain
from quantscreener.options.strategies import _legs_payoff, rank_strategies, sample_from_quantiles


def test_put_call_parity():
    s, k, t, r, iv = 24000, 24100, 7 / 365, 0.065, 0.13
    c, p = bs_price(s, k, t, r, iv, "C"), bs_price(s, k, t, r, iv, "P")
    assert c - p == pytest.approx(s - k * math.exp(-r * t), abs=1e-6)


def test_implied_vol_roundtrip():
    price = bs_price(24000, 24000, 5 / 365, 0.065, 0.142, "C")
    assert implied_vol(price, 24000, 24000, 5 / 365, 0.065, "C") == pytest.approx(0.142, abs=1e-4)


def test_greeks_signs():
    gc = bs_greeks(24000, 24000, 7 / 365, 0.065, 0.13, "C")
    gp = bs_greeks(24000, 24000, 7 / 365, 0.065, 0.13, "P")
    assert 0.4 < gc["delta"] < 0.6 and -0.6 < gp["delta"] < -0.4
    assert gc["gamma"] > 0 and gc["theta"] < 0 and gc["vega"] > 0


def test_max_pain_is_where_writers_pay_least():
    rows = [{"strike": k, "ce_oi": ce, "pe_oi": pe} for k, ce, pe in
            [(23800, 10, 500), (23900, 50, 400), (24000, 300, 300), (24100, 400, 40), (24200, 500, 10)]]
    assert max_pain(rows) == 24000


def _chain(spot=24000.0, iv=0.13, t=5 / 365):
    rows = []
    for k in np.arange(spot - 1500, spot + 1550, 50):
        rows.append({"strike": float(k), "ce_oi": 1e5, "pe_oi": 1e5, "ce_chg_oi": 0, "pe_chg_oi": 0,
                     "ce_iv": iv * 100, "pe_iv": iv * 100, "ce_volume": 0, "pe_volume": 0,
                     "ce_ltp": bs_price(spot, k, t, 0.065, iv, "C"), "pe_ltp": bs_price(spot, k, t, 0.065, iv, "P")})
    return {"spot": spot, "expiry": "08-Dec-2026", "rows": rows, "source": "test"}


def test_expected_move_matches_iv():
    s = chain_summary(_chain(), 5 / 365)
    assert s["expected_move_1sd"] == pytest.approx(24000 * 0.13 * math.sqrt(5 / 365), rel=1e-6)
    assert s["pcr_oi"] == pytest.approx(1.0)


def test_iron_butterfly_breakevens_and_max_profit_are_exact():
    chain = _chain()
    q = {0.05: 23400, 0.25: 23800, 0.5: 24000, 0.75: 24200, 0.95: 24600}
    res = rank_strategies(chain, q, lot_size=65, t_years=5 / 365)
    fly = next(x for x in res["strategies"] if x["name"] == "Iron butterfly")
    credit = fly["net_premium_per_lot"] / 65
    lo, hi = fly["breakevens"]
    assert lo == pytest.approx(24000 - credit, abs=0.2) and hi == pytest.approx(24000 + credit, abs=0.2)
    assert fly["max_profit_per_lot"] == pytest.approx(fly["net_premium_per_lot"], rel=1e-9)


def test_fairly_priced_chain_has_no_free_lunch():
    """If the forecast equals the market's own lognormal distribution, every
    strategy's EV should be ~0 (only costs), i.e. the ranking finds no edge."""
    spot, iv, t = 24000.0, 0.13, 5 / 365
    sd = iv * math.sqrt(t)
    from scipy.stats import norm
    fwd = spot * math.exp(0.065 * t)  # Black-Scholes prices are fair against the forward, not spot
    q = {p: fwd * math.exp(-0.5 * sd * sd + norm.ppf(p) * sd) for p in (0.05, 0.25, 0.5, 0.75, 0.95)}
    res = rank_strategies(_chain(spot, iv, t), q, lot_size=65, t_years=t, cost_per_leg=0.0)
    for x in res["strategies"]:
        premium_at_risk = abs(x["net_premium_per_lot"]) or 1
        assert abs(x["expected_pnl_per_lot"]) / premium_at_risk < 0.01, x["name"]  # <1% of premium


def test_sampling_respects_quantiles():
    q = {0.05: 90.0, 0.25: 97.0, 0.5: 100.0, 0.75: 103.0, 0.95: 110.0}
    s = sample_from_quantiles(q, n=200001)
    for p, v in q.items():
        assert np.quantile(s, p) == pytest.approx(v, abs=0.4)


def test_payoff_long_call():
    pay = _legs_payoff([("C", 100, 1, 5.0)], np.array([90.0, 100.0, 110.0]))
    assert list(pay) == [-5.0, -5.0, 5.0]


def test_a_gap_that_is_still_to_come_is_no_reason_to_buy_at_last_night_s_prices(tmp_path, monkeypatch):
    """25 December 2026: with the market shut the desk showed a long call worth ₹1,604 a lot, nearly all
    of it the rise it expected at the next open, when the calls would open dearer too."""
    from datetime import datetime, timedelta

    from quantscreener.config import Settings
    from quantscreener.data.base import IST
    from quantscreener.engine import Engine
    eng = Engine(settings=Settings(_env_file=None, synthetic=True, db_path=str(tmp_path / "o.db"), cache_dir=str(tmp_path)), markets="IN")
    d = eng.desks["IN"]
    chain = d.p.option_chain("NIFTY")
    exp, spot = datetime.strptime(chain["expiry"], "%d-%b-%Y").date(), chain["spot"]
    now = datetime.combine(d.cal.previous_trading_day(exp), datetime.min.time(), IST) + timedelta(hours=11)
    monkeypatch.setattr(d.p, "option_chain", lambda s: chain)
    monkeypatch.setattr(d.cal, "now", lambda: now)

    def desk(up, is_open):
        monkeypatch.setattr(d.cal, "is_open", lambda ts=None: is_open)
        w = {"q05": -.02, "q25": -.007, "q50": 0, "q75": .007, "q95": .02}
        r = d._options({"spot": spot, "daily": {"skill": {}, "path": [{"date": exp.isoformat(), **{k: spot * (1 + up + x) for k, x in w.items()}}]}})
        return r, {x["name"]: x["expected_pnl_per_lot"] for x in r["strategies"]}
    (up_shut, a), (flat_shut, b), (up_open, c) = desk(.004, False), desk(0, False), desk(.004, True)
    call = next(n for n in a if n.startswith("Long call"))
    assert a[call] == pytest.approx(b[call], abs=60) and c[call] > a[call] + 1000  # shut: the view on direction is worth nothing; open: it counts
    assert up_shut["desk"]["shut"] and not up_open["desk"]["shut"]
    assert up_shut["forecast_median"] == pytest.approx(up_open["forecast_median"], rel=1e-3) and up_shut["forecast_median"] > flat_shut["forecast_median"]  # still shown
