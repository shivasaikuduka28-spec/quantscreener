"""Rank option strategies by expected value under a forecast distribution for
the index at expiry, using live chain premiums.

Under the market's own (risk-neutral) distribution every fairly priced
strategy has ~zero EV (tests/test_options.py checks this to within 1% of
premium), so a positive EV means the forecast disagrees with the market. The
desk's forecast is centred where the option prices put the index (`forward`),
so it disagrees only about how far the index can move, up or down. Treat it as
a quantified second opinion, not a guarantee.
"""
from __future__ import annotations

import numpy as np
from scipy.stats import norm

from .analytics import chain_summary

COST_PER_LEG = 60.0  # brokerage, exchange fees, GST and stamp duty per leg and lot (INR, rough)
Q_LEVELS = np.array([0.05, 0.25, 0.5, 0.75, 0.95])
Z_LEVELS = norm.ppf(Q_LEVELS)


def sample_from_quantiles(qvals: dict[float, float], n: int = 20000) -> np.ndarray:
    """Draw from the distribution described by 5 quantiles.

    The quantile function is interpolated piecewise-linearly in *normal-score*
    space (exact for a normal/lognormal, flexible for skew and fat tails) and
    extrapolated linearly beyond the 5%/95% points. Linear interpolation in
    probability space would fatten the shoulders and bias option payoffs up by
    about 2%, which systematically favours buying premium. Stratified normal
    scores make the result deterministic (no Monte-Carlo noise between refreshes).
    """
    q = np.maximum.accumulate(np.array([qvals[k] for k in (0.05, 0.25, 0.5, 0.75, 0.95)], dtype=float))
    z = norm.ppf((np.arange(n) + 0.5) / n)
    out = np.interp(z, Z_LEVELS, q)
    lo, hi = z < Z_LEVELS[0], z > Z_LEVELS[-1]
    out[lo] = q[0] + (z[lo] - Z_LEVELS[0]) * (q[1] - q[0]) / (Z_LEVELS[1] - Z_LEVELS[0])
    out[hi] = q[-1] + (z[hi] - Z_LEVELS[-1]) * (q[-1] - q[-2]) / (Z_LEVELS[-1] - Z_LEVELS[-2])
    return out


def _row(rows, strike):
    return min(rows, key=lambda r: abs(r["strike"] - strike))


def _legs_payoff(legs, s_t: np.ndarray) -> np.ndarray:
    pay = np.zeros_like(s_t)
    for kind, k, qty, prem in legs:  # qty>0 long, <0 short
        intrinsic = np.maximum(s_t - k, 0) if kind == "C" else np.maximum(k - s_t, 0)
        pay += qty * (intrinsic - prem)
    return pay


def candidate_strategies(chain: dict, step: float = 50.0) -> list[dict]:
    rows = [r for r in chain["rows"] if r["ce_ltp"] > 0 and r["pe_ltp"] > 0]
    if not rows:
        return []
    spot = chain["spot"]
    atm = round(spot / step) * step
    width = 4 * step
    def c(k):
        return _row(rows, k)["ce_ltp"]
    def p(k):
        return _row(rows, k)["pe_ltp"]
    straddle = c(atm) + p(atm)
    sd = max(round(straddle * 1.25 / step) * step, 2 * step)
    S = [
        ("Long call (ATM)", "bullish", [("C", atm, 1, c(atm))]),
        ("Long put (ATM)", "bearish", [("P", atm, 1, p(atm))]),
        ("Bull call spread", "bullish", [("C", atm, 1, c(atm)), ("C", atm + width, -1, c(atm + width))]),
        ("Bear put spread", "bearish", [("P", atm, 1, p(atm)), ("P", atm - width, -1, p(atm - width))]),
        ("Bull put spread (credit)", "mildly bullish", [("P", atm - step, -1, p(atm - step)), ("P", atm - step - width, 1, p(atm - step - width))]),
        ("Bear call spread (credit)", "mildly bearish", [("C", atm + step, -1, c(atm + step)), ("C", atm + step + width, 1, c(atm + step + width))]),
        ("Iron condor (~1 SD)", "range-bound", [
            ("P", atm - sd, -1, p(atm - sd)), ("P", atm - sd - width, 1, p(atm - sd - width)),
            ("C", atm + sd, -1, c(atm + sd)), ("C", atm + sd + width, 1, c(atm + sd + width))]),
        ("Iron butterfly", "pinned near ATM", [
            ("P", atm, -1, p(atm)), ("C", atm, -1, c(atm)),
            ("P", atm - 2 * width, 1, p(atm - 2 * width)), ("C", atm + 2 * width, 1, c(atm + 2 * width))]),
        ("Long straddle", "big move either way", [("C", atm, 1, c(atm)), ("P", atm, 1, p(atm))]),
    ]
    return [{"name": n, "view": v, "legs": legs} for n, v, legs in S]


def rank_strategies(chain: dict, expiry_quantiles: dict[float, float], lot_size: int,
                    t_years: float, cost_per_leg: float = COST_PER_LEG, forward: float | None = None) -> dict:
    """expiry_quantiles: forecast quantiles of the Nifty's level at expiry;
    forward: move the forecast so that it averages this level (no view on direction)."""
    summary = chain_summary(chain, t_years)
    s_t = sample_from_quantiles(expiry_quantiles)
    if forward:
        s_t = s_t * (forward / s_t.mean())
    spot = chain["spot"]
    implied_sd = summary["expected_move_1sd"]
    model_sd = float(np.std(s_t))
    out = []
    for strat in candidate_strategies(chain):
        pay = _legs_payoff(strat["legs"], s_t) * lot_size - cost_per_leg * len(strat["legs"])
        strikes = [k for _, k, _, _ in strat["legs"]]
        grid = np.union1d(np.linspace(spot * 0.85, spot * 1.15, 601), strikes)
        gpay = _legs_payoff(strat["legs"], grid) * lot_size
        max_loss = float(gpay.min())
        max_profit = float(gpay.max())
        unlimited = strat["name"].startswith(("Long call", "Long put", "Long straddle"))
        ev = float(pay.mean())
        idx = np.where(np.diff(np.sign(gpay)) != 0)[0]
        # linear interpolation between the grid points that bracket each zero crossing
        be = grid[idx] - gpay[idx] * (grid[idx + 1] - grid[idx]) / (gpay[idx + 1] - gpay[idx])
        be = np.unique(np.round(be, 1))
        out.append({
            "name": strat["name"], "view": strat["view"],
            "legs": [{"type": k, "strike": s, "side": "BUY" if q > 0 else "SELL", "premium": pr} for k, s, q, pr in strat["legs"]],
            "net_premium_per_lot": float(-sum(q * pr for _, _, q, pr in strat["legs"]) * lot_size),
            "expected_pnl_per_lot": ev,
            "prob_profit": float((pay > 0).mean()),
            "max_loss_per_lot": max_loss,
            "max_profit_per_lot": None if unlimited else max_profit,
            "ev_to_risk": float(ev / abs(max_loss)) if max_loss < 0 else None,
            "breakevens": [round(float(x), 1) for x in be],
            "pnl_p05": float(np.quantile(pay, 0.05)), "pnl_p95": float(np.quantile(pay, 0.95)),
        })
    out.sort(key=lambda r: (r["ev_to_risk"] if r["ev_to_risk"] is not None else -9), reverse=True)
    vol_view = "By our range options are dear: they price in more movement than we expect" if model_sd < implied_sd * 0.9 else \
        "By our range options are cheap: they price in less movement than we expect" if model_sd > implied_sd * 1.1 else \
        "Options price in about as much movement as we expect"
    return {"summary": summary, "model_sd_points": model_sd, "implied_sd_points": implied_sd,
            "vol_view": vol_view, "range90": [float(x) for x in np.quantile(s_t, (.05, .95))], "strategies": out,
            "lot_size": lot_size}
