import numpy as np
import pandas as pd

from quantscreener.compute import COMPUTE  # fit on the one compute thread, as the app does (see compute.py)
from quantscreener.data.base import IST
from quantscreener.features import daily_features
from quantscreener.models.backtest import walk_forward
from quantscreener.models.forecaster import MultiHorizonForecaster


def _series(n=1500, ar=0.0, seed=0):
    rng = np.random.default_rng(seed)
    r = np.zeros(n)
    eps = rng.standard_normal(n) * 0.01
    for t in range(1, n):
        r[t] = ar * r[t - 1] + eps[t]
    close = 20000 * np.exp(np.cumsum(r))
    idx = pd.bdate_range("2019-01-01", periods=n, tz=IST)
    o = close * np.exp(rng.normal(0, 0.002, n))
    df = pd.DataFrame({"open": o, "high": np.maximum(o, close) * 1.003, "low": np.minimum(o, close) * 0.997,
                       "close": close, "volume": 1e6}, index=idx)
    return df


def test_features_have_no_lookahead():
    df = _series(600)
    full = daily_features(df)
    cut = daily_features(df.iloc[:400])
    pd.testing.assert_frame_equal(full.iloc[:400], cut, check_freq=False)


def test_random_walk_gets_no_fake_edge_and_calibrated_bands():
    df = _series(1600, ar=0.0, seed=1)
    f = daily_features(df)
    res = COMPUTE.run(walk_forward, f, df["close"], None, horizon=1, bars_per_year=250, halflife=20,
                      min_train=700, step=126)
    # On pure noise the model must not claim skill...
    assert 0.44 < res["direction_hit_rate"] < 0.56 or np.isnan(res["direction_hit_rate"])
    # ...and the 90% band must cover roughly 90% of outcomes.
    assert 0.84 < res["band90_coverage"] < 0.96


def test_planted_signal_is_found():
    df = _series(1600, ar=0.25, seed=2)  # strong next-day autocorrelation
    f = daily_features(df)
    m = COMPUTE.run(MultiHorizonForecaster([1], 250, 20).fit, f, df["close"])
    met = m.fits[1].metrics
    assert met["shrink"] > 0 and met["val_hit_rate"] > 0.55 and met["val_ic"] > 0.1


def test_forecast_quantiles_are_ordered():
    df = _series(900, seed=3)
    f = daily_features(df)
    m = COMPUTE.run(MultiHorizonForecaster([1, 5], 250, 20).fit, f, df["close"])
    out = COMPUTE.run(m.predict_last, f, df["close"])
    for h, d in out.items():
        q = [d["q"][k] for k in (0.05, 0.25, 0.5, 0.75, 0.95)]
        assert q == sorted(q)
        assert 0 < d["p_up"] < 1
    # longer horizon => wider band
    assert out[5]["q"][0.95] - out[5]["q"][0.05] > out[1]["q"][0.95] - out[1]["q"][0.05]
