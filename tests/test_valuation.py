"""Fair value: lenders on book value, everyone else on their own industry's P/E,
analyst targets discounted to today, and broken inputs caught."""
import numpy as np
import pandas as pd
import pytest

from quantscreener.equity import valuation as v

BANKS = {  # price, P/B, ROE, promoter (state) holding
    "PVT1": (1700, 2.7, .17, .00), "PVT2": (1200, 2.0, .15, .08), "PVT3": (1900, 2.3, .13, .26), "PVT4": (220, 1.6, .12, .00),
    "PVT5": (900, 1.9, .14, .15), "PSU1": (1050, 1.5, .17, .57), "PSU2": (110, 0.9, .15, .70), "PSU3": (120, 0.85, .15, .73),
    "PSU4": (150, 1.0, .16, .63), "PSU5": (60, 1.1, .17, .80)}


def market():
    funds, price, sector = {}, {}, {}
    for s, (p, pb, roe, held) in BANKS.items():
        eps = p / pb * roe
        funds[s] = {"industry": "Banks - Regional", "priceToBook": pb, "bookValue": p / pb, "returnOnEquity": roe, "trailingEps": eps,
                    "forwardEps": eps * 1.1, "heldPercentInsiders": held, "targetMeanPrice": p * 1.12, "numberOfAnalystOpinions": 30,
                    "earningsGrowth": 0.3}
        price[s], sector[s] = p, "Financial Services"
    for i in range(8):  # insurers and exchanges on far higher multiples, in the same NSE sector
        s = f"FIN{i}"
        funds[s] = {"industry": "Financial Data & Stock Exchanges" if i % 2 else "Asset Management", "priceToBook": 12, "bookValue": 100,
                    "returnOnEquity": .3, "trailingEps": 25, "forwardEps": 28}
        price[s], sector[s] = 25 * (45 + i), "Financial Services"
    for i in range(7):
        s = f"IT{i}"
        funds[s] = {"industry": "Information Technology Services", "priceToBook": 6, "bookValue": 200, "returnOnEquity": .28,
                    "trailingEps": 50, "forwardEps": 55, "targetMeanPrice": 50 * (22 + i) * 1.12, "numberOfAnalystOpinions": 20}
        price[s], sector[s] = 50 * (22 + i), "Information Technology"
    return funds, pd.Series(price, dtype=float), pd.Series(sector)


def test_banks_are_not_valued_like_exchanges():
    funds, price, sector = market()
    d = v.fair_values(funds, price, sector, 0.12)
    up = d["fair_value"] / price - 1
    assert (d.loc[list(BANKS), "kind"] == "bank").all()
    # fairly priced banks come out close to fair: no +98% for a state bank at 7 times earnings
    assert up[list(BANKS)].abs().max() < 0.25
    assert up["FIN0"] > -0.2  # and an exchange is not valued like a bank
    psu = d.loc["PSU3"]
    assert "price/book" in psu["peers_basis"] and abs(psu["fv_peers"] / price["PSU3"] - 1) < 0.35
    assert psu["confidence"] in ("high", "medium")


def test_a_target_is_a_price_a_year_out():
    funds, price, sector = market()
    d = v.fair_values(funds, price, sector, 0.12)
    assert d.at["IT3", "fv_street"] == pytest.approx(price["IT3"])  # a +12% target is just a year's required return
    assert "industry" in d.at["IT3", "peers_basis"] and d.at["IT3", "confidence"] == "high"


def test_eps_left_on_the_old_share_count_is_corrected():
    f = {"trailingEps": 900.0, "forwardEps": 100.0, "marketCap": 4_000e7, "quarterly": {"Net Income": {
        "2025-12-31": 25e7, "2026-03-31": 25e7, "2026-06-30": 25e7, "2026-09-30": 25e7}}}
    price = 4_000.0  # 1 crore shares after a 1:9 bonus; net income of 100 crore is 100 a share, not 900
    eps, note = v.clean_eps(f, price)
    assert eps == pytest.approx(100.0) and "split or bonus" in note
    ok, none = v.clean_eps({**f, "trailingEps": 104.0}, price)
    assert ok == 104.0 and none is None
    usd = {**f, "trailingEps": 100.0, "quarterly": {"Net Income": {k: x / 90 for k, x in f["quarterly"]["Net Income"].items()}}}
    assert v.clean_eps(usd, price) == (100.0, None)  # accounts in dollars: not a split


def test_implausible_values_are_marked_not_believed():
    funds, price, sector = market()
    funds["IT0"] |= {"trailingEps": 400.0, "forwardEps": 420.0}  # nonsense: a P/E of 3 among peers at 25
    d = v.fair_values(funds, price, sector, 0.12)
    assert d.at["IT0", "confidence"] == "unreliable" and d.at["IT0", "note"]
    funds["LIFE"] = {"industry": "Insurance - Life", "trailingEps": 10, "forwardEps": 11}
    price["LIFE"], sector["LIFE"] = 800.0, "Financial Services"
    d = v.fair_values(funds, price, sector, 0.12)
    assert np.isnan(d.at["LIFE", "fair_value"]) and pd.isna(d.at["LIFE", "confidence"])  # nothing sound to value it on


def test_one_corrected_eps_among_many_untouched_ones():
    """One stock carries a note, the rest none: the missing notes must stay
    missing instead of turning into text (this broke the US list once)."""
    funds, price, sector = market()
    q = {f"2026-0{i}-30": 300e7 / 4 for i in (1, 3, 6, 9)}
    funds["IT0"] |= {"trailingEps": 100.0, "marketCap": price["IT0"] * 6e7, "quarterly": {"Net Income": q}}  # 50 a share since a 1:1 bonus
    funds["IT1"] |= {"trailingEps": 400.0, "forwardEps": 420.0}  # unreliable, but nothing was corrected
    d = v.fair_values(funds, price, sector, 0.09)
    assert "split or bonus" in d.at["IT0", "note"]
    assert "input is wrong" in d.at["IT1", "note"] or "far apart" in d.at["IT1", "note"]
    assert all(n is None or isinstance(n, str) for n in d["note"])


def test_missing_data_is_survivable():
    price = pd.Series({"A": 10.0, "B": 20.0})
    d = v.fair_values({"A": {}, "B": None}, price, pd.Series({"A": "IT", "B": None}), 0.12)
    assert d["fair_value"].isna().all() and d["confidence"].isna().all()


def test_kinds():
    assert v.kind("Financials", "Credit Services", pb=14) == "standard" and v.kind("Financials", "Credit Services", pb=3) == "lender"
    assert v.kind("Metals & Mining", None) == "cyclical" and v.kind("Oil Gas & Consumable Fuels", "Oil & Gas Refining & Marketing") == "cyclical"
    assert v.kind("Financial Services", None, "Bank of X Limited") == "bank" and v.kind("FMCG", "Packaged Foods") == "standard"
