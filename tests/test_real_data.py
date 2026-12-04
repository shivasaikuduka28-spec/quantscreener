"""The daily model on REAL market history (S&P 500, 1999-2018, bundled with the
arch package, so no network): bands must be honest out of sample, and the
GJR-GARCH volatility model must beat EWMA on the interval score, as it did
in the full walk-forward behind the README's numbers."""
import pytest

from quantscreener.compute import COMPUTE

pytest.importorskip("arch")


def test_daily_bands_are_calibrated_on_real_sp500_and_garch_helps():
    from quantscreener.models import validate
    rows = COMPUTE.run(validate.run, datasets=("sp500",), horizons=(1,), step=504, log=None)
    by = {r["vol_model"]: r for r in rows}
    for r in rows:
        assert r["n_predictions"] > 3000  # 2005-2018 out of sample
        assert 0.87 <= r["band90_coverage"] <= 0.93, r
    assert by["garch"]["interval_score_90_pct"] < by["ewma"]["interval_score_90_pct"]
