"""What is a share worth today? Two independent views, blended:

* The Street: analysts' mean target. A target is a price 12 months out, so it is
  discounted by a year's required return before it is compared with today's
  price; undiscounted, a fairly priced stock looks ~12% cheap.
* Peers, by type of company. Lenders are valued on book value, because their
  assets are the business: price/book rises with return on equity, and
  government-controlled banks trade below private ones at the same return.
  Everyone else gets the median P/E of its own industry on next year's expected
  earnings. A bank valued on the P/E of insurers and exchanges, or on a growth
  multiple, looks far cheaper than it is.

The two views are shown as a range with a confidence label. Where they disagree
widely, or the result is implausible, the number is marked as such and does not
count for or against the stock.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

MIN_PEERS = 5
MIN_ANALYSTS = 3
MAX_UPSIDE = 0.60          # beyond this an input is wrong more often than the market is
CYCLICAL_INDUSTRIES = ("steel", "aluminum", "copper", "coking coal", "thermal coal", "industrial metals", "precious metals",
                       "oil & gas", "marine shipping", "agricultural inputs", "airlines", "paper & paper")
CYCLICAL_SECTORS = ("metals", "mining", "oil", "energy")


def kind(sector: str | None, industry: str | None, name: str | None = None, pb: float | None = None) -> str:
    """bank | lender | insurer | cyclical | standard"""
    i, s, n = (x.lower() if isinstance(x, str) else "" for x in (industry, sector, name))
    if i.startswith("banks") or (not i and "financ" in s and "bank" in n):
        return "bank"
    if i in ("credit services", "mortgage finance") and (pb is None or not math.isfinite(pb) or pb < 8):
        return "lender"  # above that it is a payments network, not a balance sheet
    if i.startswith("insurance"):
        return "insurer"
    if any(k in i for k in CYCLICAL_INDUSTRIES) or (not i and any(k in s for k in CYCLICAL_SECTORS)):
        return "cyclical"
    return "standard"


def clean_eps(f: dict, price: float) -> tuple[float | None, str | None]:
    """Trailing EPS, checked against net income and the share count implied by
    the market value. After a split or bonus the reported per-share figure can
    stay on the old share count for months; net income and market value don't."""
    eps, mcap = _f(f.get("trailingEps")), _f(f.get("marketCap"))
    ni = [v for _, v in sorted(((f.get("quarterly") or {}).get("Net Income") or {}).items())][-4:]
    if eps is None or not mcap or not price or len(ni) < 4 or eps <= 0:
        return eps, None
    implied = sum(ni) / (mcap / price)
    if implied <= 0:
        return eps, None
    ratio = eps / implied
    # a split or bonus multiplies the share count by 1.5 to 20; bigger gaps are a currency mix-up
    if 1.6 <= ratio <= 25:
        feps = _f(f.get("forwardEps"))
        if feps is None or abs(math.log(max(feps, 1e-9) / implied)) < abs(math.log(max(feps, 1e-9) / eps)):
            return implied, f"EPS corrected from {eps:.1f} to {implied:.1f}: the reported figure predates a split or bonus"
    return eps, None


def _f(x) -> float | None:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _peer_multiple(mult: pd.Series, industry: pd.Series, sector: pd.Series, lo: float, hi: float) -> tuple[pd.Series, pd.Series]:
    """Median multiple of the stock's own industry (sector, then everyone, when
    there are too few peers), leaving the stock itself out."""
    ok = mult.where((mult > lo) & (mult < hi))
    out, basis = pd.Series(np.nan, index=mult.index), pd.Series(None, index=mult.index, dtype=object)
    for s in mult.index:
        for group, label in ((industry, "industry"), (sector, "sector"), (None, "market")):
            if group is not None and (group.get(s) is None or pd.isna(group.get(s))):
                continue
            peers = (ok if group is None else ok[group == group[s]]).drop(s, errors="ignore").dropna()
            if len(peers) >= MIN_PEERS:
                out[s], basis[s] = float(peers.median()), f"{label} ({len(peers)})"
                break
    return out, basis


def _book_multiple(d: pd.DataFrame) -> pd.Series:
    """Price/book a lender's return on equity earns among its peers: a line
    through log(P/B) against ROE, with a step for government-controlled lenders."""
    x = d[(d["pb"] > 0.2) & (d["pb"] < 8) & d["roe"].notna()]
    roe = d["roe"].clip(0.0, 0.30)
    if len(x) < 8:
        med_pb, med_roe = x["pb"].median(), x["roe"].clip(0.02, 0.30).median()
        return (med_pb * (roe / med_roe).clip(0.6, 1.5)) if len(x) >= 3 else pd.Series(np.nan, index=d.index)
    state = d["state_owned"].fillna(False).astype(float)
    cols = [np.ones(len(x)), x["roe"].clip(0.0, 0.30)]
    use_state = 3 <= state[x.index].sum() <= len(x) - 3
    if use_state:
        cols.append(state[x.index])
    A, y = np.column_stack(cols), np.log(x["pb"].to_numpy())
    # a little ridge on the slopes keeps a handful of peers from bending the line
    P = np.diag([0.0] + [0.02 * len(x) * A[:, j].var() for j in range(1, A.shape[1])])
    b = np.linalg.solve(A.T @ A + P, A.T @ y)
    fit = b[0] + max(b[1], 0.0) * roe + (b[2] * state if use_state else 0.0)
    return np.exp(fit).clip(0.4, 6.0)


def fair_values(funds: dict[str, dict], price: pd.Series, sector: pd.Series, cost_of_equity: float = 0.12) -> pd.DataFrame:
    """One row per stock: fair_value, its two legs, the range, confidence and notes."""
    idx = price.index
    get = lambda k: pd.Series({s: _f((funds.get(s) or {}).get(k)) for s in idx}, dtype=float)
    industry = pd.Series({s: (funds.get(s) or {}).get("industry") for s in idx}, dtype=object)
    pb, roe, bvps, feps = get("priceToBook"), get("returnOnEquity"), get("bookValue"), get("forwardEps")
    held = get("heldPercentInsiders")
    d = pd.DataFrame(index=idx)
    d["kind"] = [kind(sector.get(s), industry.get(s), (funds.get(s) or {}).get("longName"), pb.get(s)) for s in idx]
    fixed = {s: clean_eps(funds.get(s) or {}, float(price[s])) for s in idx}
    eps = pd.Series({s: v[0] for s, v in fixed.items()}, dtype=float)
    d["eps"], d["pe"] = eps, (price / eps).where(eps > 0)
    d["fwd_pe"] = (price / feps).where(feps > 0)
    d["eps_note"] = pd.Series({s: fixed[s][1] for s in idx}, index=idx, dtype=object)  # keeps None as None

    # peers: P/E on next year's earnings, else on last year's
    book = d["kind"].isin(["bank", "lender"])
    ins = d["kind"] == "insurer"  # insurers are valued on embedded value, which these feeds don't carry
    # a lender's or insurer's P/E says nothing about an exchange or an asset manager in the same sector
    fwd_mult, fwd_basis = _peer_multiple(d["fwd_pe"].mask(book | ins), industry, sector, 3, 120)
    ttm_mult, ttm_basis = _peer_multiple(d["pe"].mask(book | ins), industry, sector, 3, 120)
    by_fwd = feps * fwd_mult
    by_ttm = eps * ttm_mult
    peers = by_fwd.where(feps > 0).fillna(by_ttm.where(eps > 0))
    basis = ("forward P/E of its " + fwd_basis.astype("string")).where(by_fwd.notna() & (feps > 0),
                                                                        "P/E of its " + ttm_basis.astype("string"))
    if book.any():
        g = pd.DataFrame({"pb": pb, "roe": roe, "state_owned": (held >= 0.5) & (d["kind"] == "bank")})[book]
        m = _book_multiple(g)
        peers[book] = (bvps[book] * m).where(bvps[book] > 0)
        basis[book] = "price/book its return on equity earns among lenders"
    peers[ins], basis[ins] = np.nan, None
    d["fv_peers"], d["peers_basis"] = peers, basis.astype(object).where(peers.notna(), None)
    d["peer_pe"] = fwd_mult.where(feps > 0, ttm_mult).mask(book | ins)

    n = get("numberOfAnalystOpinions").fillna(0)
    target = get("targetMeanPrice").where(n >= MIN_ANALYSTS)
    street = target / (1 + cost_of_equity)
    d["fv_street"] = street
    # the Street counts more where more people follow the stock, and where peers say little
    w = pd.Series(np.where(n >= 10, 0.67, 0.5), index=idx).where(street.notna(), 0.0)
    w = w.where(d["kind"] != "cyclical", np.where(street.notna(), 0.8, 0.0))  # a P/E at the top of a cycle flatters
    w = w.where(peers.notna(), np.where(street.notna(), 1.0, 0.0))
    logs = w * np.log(street.where(street > 0)).fillna(0.0) + (1 - w) * np.log(peers.where(peers > 0)).fillna(0.0)
    fv = np.exp(logs).where(street.notna() | peers.notna())
    legs = pd.concat([street, peers], axis=1)
    d["fair_low"], d["fair_high"] = legs.min(axis=1), legs.max(axis=1)
    gap = d["fair_high"] / d["fair_low"] - 1
    up = fv / price - 1
    conf = np.where(street.notna() & peers.notna() & (gap <= 0.25) & (n >= 8), "high",
                    np.where((gap <= 0.6) & street.notna(), "medium", "low"))
    d["fair_value"] = fv
    d["confidence"] = pd.Series(conf, index=idx).where(fv.notna(), None)
    wild = (up.abs() > MAX_UPSIDE) | (gap > 1.5)
    d.loc[wild & fv.notna(), "confidence"] = "unreliable"
    d["note"] = pd.Series([
        "; ".join(x for x in (
            d.at[s, "eps_note"],
            (f"the two views are far apart ({d.at[s, 'fair_low']:,.0f} to {d.at[s, 'fair_high']:,.0f})"
             if d.at[s, "confidence"] == "unreliable" and gap[s] > 0.6 else
             "an upside this large usually means an input is wrong" if d.at[s, "confidence"] == "unreliable" else None))
            if isinstance(x, str) and x) or None
        for s in idx], index=idx, dtype=object)
    return d
