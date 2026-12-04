"""The session-aware intraday volatility model and the 'today close' path."""
import numpy as np
import pandas as pd

from quantscreener.data.base import NSE
from quantscreener.features import intraday_features
from quantscreener.models.backtest import walk_forward_to_close
from quantscreener.models.forecaster import (MultiHorizonForecaster, SessionVol, conformal_quantiles,
                                             make_vol)

S = 75


def _bars(days: int, seed: int = 0, overnight: float = 0.25) -> tuple[pd.DataFrame, np.ndarray]:
    """5-minute Nifty-like bars with a known overnight share and U-shaped intraday variance."""
    rng = np.random.default_rng(seed)
    k = np.arange(S)
    u = 1 + 2.5 * np.exp(-k / 6) + 1.2 * np.exp(-(S - 1 - k) / 5)
    w = np.r_[overnight, (1 - overnight) * u[1:] / u[1:].sum()]
    rets, idx = [], []
    for day in NSE.next_trading_days(pd.Timestamp("2026-08-03").date(), days, include_start=True):
        rets.extend(np.sqrt(0.011 ** 2 * w) * rng.standard_normal(S))
        idx.extend(NSE.session_bar_times(day)[:S])
    c = 22000 * np.exp(np.cumsum(rets))
    df = pd.DataFrame({"open": c, "high": c * 1.0005, "low": c * 0.9995, "close": c, "volume": 1e5},
                      index=pd.DatetimeIndex(idx))
    return df, w


def test_session_vol_learns_the_overnight_gap_and_the_intraday_pattern():
    bars, w = _bars(60)
    sv = SessionVol(S * 248, 36).fit(bars["close"])
    assert sv.S == S and sv.open_minute == 9 * 60 + 15 and sv.bar_minutes == 5
    assert abs(sv.w[0] - w[0]) < 0.06  # overnight share
    assert sv.w[2] > 1.5 * sv.w[S // 2] and sv.w[S - 2] > sv.w[S // 2]  # busy open and close, quiet midday
    assert np.isclose(sv.w.sum(), 1.0)


def test_today_close_excludes_the_overnight_gap_and_tomorrow_includes_it():
    bars, _ = _bars(30)
    close = bars["close"]
    sv = SessionVol(S * 248, 36).fit(close)
    mid = close[close.index.time == pd.Timestamp("12:00").time()].index[-1]
    upto = close.loc[:mid]
    k = int(sv._slots(pd.DatetimeIndex([mid]))[0])
    left = S - 1 - k  # bars after 12:00 in the session
    sig = sv.sigma_path(upto, None, S)
    var = sig ** 2
    level = sv._state(upto)[1][-1]
    assert np.isclose(var[left - 1], level * sv.w[k + 1:].sum())  # to the close: today's slots only
    jump = var[left] - var[left - 1]  # the first bar of the next session carries the gap
    assert np.isclose(jump, level * sv.w[0]) and jump > 5 * (var[left - 1] - var[left - 2])
    # an EWMA model has no idea where the close is: variance grows evenly
    ew = make_vol("ewma", S * 248, 36, S).fit(close).sigma_path(upto, None, S) ** 2
    assert np.allclose(np.diff(ew), ew[0])


def test_make_vol_parses_the_level_half_life():
    assert make_vol("session:2", S * 248, 36, S).level_halflife == 2.0
    assert make_vol("session", S * 248, 36, S).level_halflife == SessionVol.LEVEL_HALFLIFE_DAYS
    assert make_vol("ewma", S * 248, 36, S).name == "ewma"


def test_conformal_quantiles_widen_with_few_independent_windows():
    r = np.random.default_rng(1).standard_normal(5000)
    many, few = conformal_quantiles(r, 5000), conformal_quantiles(r, 15)
    assert abs(many[0.95] - np.quantile(r, 0.95)) < 0.02 and abs(many[0.05] - np.quantile(r, 0.05)) < 0.02
    assert few[0.95] > many[0.95] + 0.1 and few[0.05] < many[0.05] - 0.1
    assert few[0.5] == many[0.5]


def test_today_close_walk_forward_scores_the_live_path():
    bars, _ = _bars(24, seed=3)
    close = bars["close"]
    f = intraday_features(bars, None, NSE.open_minute, NSE.session_minutes)
    H = [1, 3, 6, 12, 24, 48, S]
    r = walk_forward_to_close(f, close, None, H, S * 248, 36, min_train=900, step=5 * S, vol_model="session:1")
    df = r["_frame"]
    assert r["horizon"] == "close" and r["n_predictions"] == len(df) > 500
    assert (df["bars_left"] >= 1).all() and (df["bars_left"] <= S - 1).all()
    # the target is the move to that session's last bar
    t = df.index[10]
    day_close = close[close.index.date == t.date()].iloc[-1]
    assert np.isclose(df["realised"].iloc[10], np.log(day_close / close.loc[t]))
    assert 0.6 < r["band90_coverage"] <= 1.0
    # the live path for the last bar of a fold equals what the test scored
    m = MultiHorizonForecaster(H, S * 248, 36, vol_model="session:1").fit(f.iloc[:1200], close.iloc[:1200])
    row = 1300
    p = m.path(f.iloc[: row + 1], close.iloc[: row + 1], None, S)
    q = m.quantiles_at(f, close, None, np.array([row]), np.array([7]))
    assert np.isclose(p[0.95][6], q[0.95][0]) and np.isclose(p[0.05][6], q[0.05][0])
