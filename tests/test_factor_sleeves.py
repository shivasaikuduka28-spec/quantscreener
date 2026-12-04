"""The classic factor rules the screener's ML ranking is compared with."""
import numpy as np
import pandas as pd

from quantscreener.config import Settings
from quantscreener.equity.screener import FACTOR_H, Screener
from quantscreener.markets import get_markets


def _panel(n_syms=30, n_days=600, seed=3):
    """Daily rows per stock: momentum predicts the next month a little,
    volatility does not, and every stock has its own fixed volatility."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2022-01-03", periods=n_days)
    vol = rng.uniform(0.15, 0.45, n_syms)
    rows = []
    for i, d in enumerate(days):
        mom = rng.standard_normal(n_syms)
        fwd = 0.02 * mom + vol / np.sqrt(12) * rng.standard_normal(n_syms)
        for j in range(n_syms):
            rows.append({"date": d, "sym": f"S{j:02d}", "mom_12_1": mom[j], "vol_60": vol[j],
                         f"raw{FACTOR_H}": np.log1p(fwd[j]) if i < n_days - FACTOR_H else np.nan})
    return pd.DataFrame(rows).set_index("date")


def test_factor_sleeves_hold_the_top_fifth_monthly_after_costs():
    s = Settings()
    sc = Screener(None, s, get_markets(s, "IN")["IN"])
    panel = _panel()
    res = sc.factor_backtests(panel)
    rules = res["rules"]
    assert set(rules) == {"Momentum 12-1", "Low volatility", "Momentum + low volatility", "Equal-weight universe"}
    assert res["holding_days"] == FACTOR_H and res["names"] == 6 and res["periods"] == len(range(0, 600 - FACTOR_H - 1, FACTOR_H))
    # momentum carries the planted signal; low volatility only lowers risk
    assert rules["Momentum 12-1"]["cagr"] > rules["Equal-weight universe"]["cagr"] + 0.05
    assert rules["Momentum 12-1"]["win_rate_vs_benchmark"] > 0.6
    # the volatility ranking never changes here, so that sleeve never trades after month one
    assert rules["Low volatility"]["turnover"] == 0.0 and rules["Momentum 12-1"]["turnover"] > 0.5
    # costs are charged on the names that change
    free = Screener(None, s, get_markets(s, "IN")["IN"])
    free.cost = 0.0
    assert free.factor_backtests(panel)["rules"]["Momentum 12-1"]["cagr"] > rules["Momentum 12-1"]["cagr"]
    # a start date drops the earlier periods
    mid = panel.index.unique()[300]
    later = sc.factor_backtests(panel, start=mid)
    assert later["periods"] == len(range(0, 300 - FACTOR_H - 1, FACTOR_H)) and later["start"] == str(mid.date())
