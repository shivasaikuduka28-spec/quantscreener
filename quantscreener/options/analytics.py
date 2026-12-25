"""Option chain analytics: Black-Scholes pricing/greeks, implied vol, PCR, max
pain, OI support/resistance and the market-implied expected move."""
from __future__ import annotations

import math

import numpy as np
from scipy.optimize import brentq
from scipy.stats import norm


def bs_price(s: float, k: float, t: float, r: float, iv: float, kind: str) -> float:
    if t <= 0 or iv <= 0:
        return max(0.0, s - k) if kind == "C" else max(0.0, k - s)
    d1 = (math.log(s / k) + (r + 0.5 * iv * iv) * t) / (iv * math.sqrt(t))
    d2 = d1 - iv * math.sqrt(t)
    if kind == "C":
        return s * norm.cdf(d1) - k * math.exp(-r * t) * norm.cdf(d2)
    return k * math.exp(-r * t) * norm.cdf(-d2) - s * norm.cdf(-d1)


def bs_greeks(s: float, k: float, t: float, r: float, iv: float, kind: str) -> dict:
    if t <= 0 or iv <= 0:
        itm = (s > k) if kind == "C" else (s < k)
        return {"delta": (1.0 if itm else 0.0) * (1 if kind == "C" else -1), "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    sq = math.sqrt(t)
    d1 = (math.log(s / k) + (r + 0.5 * iv * iv) * t) / (iv * sq)
    d2 = d1 - iv * sq
    pdf = norm.pdf(d1)
    gamma = pdf / (s * iv * sq)
    vega = s * pdf * sq / 100  # per 1 vol point
    if kind == "C":
        delta = norm.cdf(d1)
        theta = (-s * pdf * iv / (2 * sq) - r * k * math.exp(-r * t) * norm.cdf(d2)) / 365
    else:
        delta = norm.cdf(d1) - 1
        theta = (-s * pdf * iv / (2 * sq) + r * k * math.exp(-r * t) * norm.cdf(-d2)) / 365
    return {"delta": delta, "gamma": gamma, "theta": theta, "vega": vega}


def implied_vol(price: float, s: float, k: float, t: float, r: float, kind: str) -> float | None:
    intrinsic = max(0.0, s - k) if kind == "C" else max(0.0, k - s)
    if price <= intrinsic + 1e-6 or t <= 0:
        return None
    try:
        return brentq(lambda v: bs_price(s, k, t, r, v, kind) - price, 1e-4, 5.0, xtol=1e-6)
    except ValueError:
        return None


def market_forward(rows: list[dict], spot: float, t_years: float, r: float = 0.065, n: int = 7) -> float | None:
    """Where the option prices themselves put the index at expiry: strike + call - put
    (put-call parity), the median over the n strikes nearest the money."""
    near = sorted((x for x in rows if x["ce_ltp"] > 0 and x["pe_ltp"] > 0), key=lambda x: abs(x["strike"] - spot))[:n]
    return float(np.median([x["strike"] + (x["ce_ltp"] - x["pe_ltp"]) * math.exp(r * t_years) for x in near])) if len(near) >= 3 else None


def max_pain(rows: list[dict]) -> float | None:
    if not rows:
        return None
    strikes = np.array([r["strike"] for r in rows])
    ce = np.array([r["ce_oi"] for r in rows])
    pe = np.array([r["pe_oi"] for r in rows])
    pain = [(np.maximum(0, k - strikes) * ce).sum() + (np.maximum(0, strikes - k) * pe).sum() for k in strikes]
    return float(strikes[int(np.argmin(pain))])


def chain_summary(chain: dict, t_years: float, r: float = 0.065) -> dict:
    rows = chain["rows"]
    spot = chain["spot"]
    strikes = np.array([x["strike"] for x in rows])
    atm_i = int(np.argmin(np.abs(strikes - spot)))
    atm = rows[atm_i]
    ce_oi = sum(x["ce_oi"] for x in rows)
    pe_oi = sum(x["pe_oi"] for x in rows)
    ce_chg = sum(x["ce_chg_oi"] for x in rows)
    pe_chg = sum(x["pe_chg_oi"] for x in rows)

    ivs = [v for v in (atm.get("ce_iv"), atm.get("pe_iv")) if v]
    atm_iv = float(np.mean(ivs)) / 100 if ivs else None
    if not atm_iv and atm["ce_ltp"] > 0:
        atm_iv = implied_vol(atm["ce_ltp"], spot, atm["strike"], t_years, r, "C")
    straddle = atm["ce_ltp"] + atm["pe_ltp"]

    above = [x for x in rows if x["strike"] >= spot]
    below = [x for x in rows if x["strike"] <= spot]
    resistance = sorted(above, key=lambda x: -x["ce_oi"])[:3]
    support = sorted(below, key=lambda x: -x["pe_oi"])[:3]

    pcr = pe_oi / ce_oi if ce_oi else None
    pcr_chg = pe_chg / ce_chg if ce_chg > 0 else None
    expected_move = spot * atm_iv * math.sqrt(t_years) if atm_iv else straddle * 0.8
    if pcr is None:
        bias = "neutral"
    elif pcr > 1.3:
        bias = "bullish (heavy put writing)"  # writers defend the downside
    elif pcr > 1.05:
        bias = "mildly bullish"
    elif pcr < 0.7:
        bias = "bearish (heavy call writing)"
    elif pcr < 0.95:
        bias = "mildly bearish"
    else:
        bias = "neutral"
    return {
        "spot": spot, "expiry": chain.get("expiry"), "source": chain.get("source"),
        "atm_strike": atm["strike"], "atm_iv": atm_iv, "atm_straddle": straddle,
        "expected_move_1sd": expected_move,
        "expected_range": [spot - expected_move, spot + expected_move],
        "pcr_oi": pcr, "pcr_change_oi": pcr_chg, "oi_bias": bias,
        "max_pain": max_pain(rows),
        "resistance": [{"strike": x["strike"], "oi": x["ce_oi"]} for x in resistance],
        "support": [{"strike": x["strike"], "oi": x["pe_oi"]} for x in support],
        "t_years": t_years,
    }
