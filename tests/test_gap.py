"""The opening gap: what of a forecast is already in the price when the market opens."""
from datetime import date, datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd

from quantscreener import alerts
from quantscreener.config import Settings
from quantscreener.data.base import IST
from quantscreener.markets import get_markets
from quantscreener.models.gap import WORTH, GapModel, gaps, score, walk_forward_gap
from quantscreener.models.index import IndexService

S = Settings(_env_file=None)
IN = get_markets(S, "IN")["IN"]


def market(link: float, n: int = 1400, seed: int = 2):
    """Daily prices whose opening gap follows an overseas move by `link`, plus noise."""
    rng = np.random.default_rng(seed)
    ix = pd.bdate_range("2020-01-01", periods=n, tz=IST)
    us = rng.standard_t(4, n) * 0.008
    gap, day = link * us + rng.normal(0, 0.002, n), rng.normal(0, 0.007, n)
    close = 20000 * np.exp(np.cumsum(np.r_[0.0, (gap + day)[:-1]]))
    open_ = np.r_[close[0], close[:-1] * np.exp(gap[:-1])]
    f = pd.DataFrame({"cue_sp500": us, "cue_nikkei": rng.normal(0, 0.01, n), "ret_1": rng.normal(0, 0.01, n)}, index=ix)
    f.iloc[7, 1] = np.nan  # a holiday overseas
    return f, pd.Series(open_, ix), pd.Series(close, ix), gap


def test_the_gap_is_learned_from_overnight_moves_only():
    f, o, c, gap = market(0.3)
    assert np.allclose(gaps(o, c).to_numpy()[:-1], gap[:-1])
    m = GapModel().fit(f, gaps(o, c))
    assert m.cols == ["cue_sp500", "cue_nikkei"] and m.explained > 0.5
    slope = m.beta / m.sd.to_numpy()
    assert 0.25 < slope[0] < 0.33 and abs(slope[1]) < 0.03
    night = f.tail(1).assign(cue_sp500=0.02, cue_nikkei=np.nan)
    assert 0.004 < m.predict(night)[0] < 0.008                                    # 2% up in New York: a gap up here
    assert m.predict(night.assign(cue_sp500=0.5))[0] < 0.02                       # a broken quote can't move it far
    assert m.q[0] < 0 < m.q[1]
    # nothing to learn, too little history, no overseas data: it says nothing
    assert GapModel().fit(*(lambda f, o, c, g: (f, gaps(o, c)))(*market(0.0))).explained < WORTH / 3
    assert GapModel().fit(f.tail(100), gaps(o, c).tail(100)).predict(night) is None
    assert GapModel().fit(f[["ret_1"]], gaps(o, c)).predict(f[["ret_1"]]) is None


def test_the_gap_score_uses_earlier_sessions_only():
    f, o, c, _ = market(0.3)
    wf = walk_forward_gap(f, o, c)
    s = score(wf)
    assert s["n"] == len(wf) == len(c) - 500 - 1 and s["side_right"] > 0.75 and s["side_right_big"] > 0.9 and s["explained"] > 0.5
    # change everything from one session on: what was expected before it stays the same
    k = 900
    f2, o2, c2 = f.copy(), o.copy(), c.copy()
    f2.iloc[k:, 0] *= -3; o2.iloc[k:] *= 1.1; c2.iloc[k:] *= 0.9
    a, b = wf["expected"], walk_forward_gap(f2, o2, c2)["expected"]
    before = [t for t in a.index if t < c.index[k]]
    assert np.allclose(a[before], b[before]) and not np.allclose(a.iloc[-50:], b.iloc[-50:])
    assert score(wf.head(100)) is None
    assert abs(score(walk_forward_gap(*market(0.0)[:3]))["corr"]) < 0.15


def test_a_shut_market_forecast_says_what_is_left_after_the_open():
    svc = IndexService.__new__(IndexService)
    model = SimpleNamespace(beta=np.ones(1), explained=0.4, q=(-0.001, 0.001), predict=lambda f: np.array([0.004]))
    svc.gap_model = model
    point = {"q50": 25000 * 1.005}
    o = svc._likely_open(pd.DataFrame({"x": [1.0]}), 25000.0, date(2026, 12, 28), point)
    assert o["date"] == "2026-12-28" and round(o["level"]) == 25100 and round(o["gap_pct"], 2) == 0.4 and round(o["left_pct"], 2) == 0.1
    assert o["low50"] < o["level"] < o["high50"]
    # not shown when the overnight moves explain too little of the gaps, or nothing could be learned
    model.explained = 0.05
    assert svc._likely_open(pd.DataFrame({"x": [1.0]}), 25000.0, date(2026, 12, 28), point) is None
    svc.gap_model = GapModel()
    assert svc._likely_open(pd.DataFrame({"x": [1.0]}), 25000.0, date(2026, 12, 28), point) is None

    row = {"name": "Next session close", "date": "2026-12-28", "median": 25250.0, "low90": 24900.0, "high90": 25600.0, "low50": 25100.0, "high50": 25400.0,
           "p_up": 0.66, "median_change_pct": 1.0}
    fc = {"market_open": False, "headline": {"rows": [row]}, "open": {"date": "2026-12-28", "level": 25225.0, "gap_pct": 0.9, "left_pct": 0.1}}
    early = datetime(2026, 12, 28, 8, 20, tzinfo=IST)
    said = "Likely open 25,225 (+0.90%), so +0.10% of it is left for a trade made at the open."
    brief = alerts.brief_alerts({"forecast": fc}, None, None, S, IN, early)[0][3]
    assert brief.startswith("Close: median 25,250 (+1.00%)") and f"opening gap included. {said}" in brief
    # no "big move expected" push for a gap nobody can trade; in the session a forecast starts from the price now
    assert alerts.index_alerts(fc, S, IN) == []
    push = alerts.index_alerts({**fc, "market_open": True, "open": None}, S, IN)[0]
    assert push[2] == "Nifty 50 Next session close: UP +1.00% expected" and push[3].endswith("P(up) 66%.")
    # the opening forecast is about another day than the row: not mixed up
    other = {**fc, "open": {**fc["open"], "date": "2026-12-29"}}
    assert "Likely open" not in alerts.brief_alerts({"forecast": other}, None, None, S, IN, early)[0][3]


def test_later_sessions_carry_the_next_ones_view_on(tmp_path, monkeypatch):
    """Each horizon used to have a view of its own. After a big overnight rise the two-day view was damped
    more than the one-day view, so the app forecast a fall for the day after it, out of nothing."""
    from quantscreener.engine import Engine
    eng = Engine(settings=Settings(_env_file=None, synthetic=True, db_path=str(tmp_path / "g.db"), cache_dir=str(tmp_path)), markets="IN")
    svc = eng.desks["IN"].index
    idx, vix, _ = svc._daily_inputs()
    # New York's closes, which the next opening gap follows; last night it rose 4%
    rng = np.random.default_rng(4)
    night = rng.normal(0, 0.01, len(idx))
    c = idx["close"] * np.exp(np.r_[0.0, np.cumsum(0.8 * night)[:-1]])
    idx = idx.assign(close=c, open=np.r_[c.iloc[0], (c * np.exp(0.8 * night)).to_numpy()[:-1]])
    idx["high"], idx["low"] = idx[["open", "close"]].max(axis=1) * 1.002, idx[["open", "close"]].min(axis=1) * 0.998
    night[-1] = 0.04
    known = pd.DatetimeIndex(idx.index).normalize().tz_convert("UTC") + pd.Timedelta(hours=26)  # after this close, before the next open
    inputs = {"daily": (idx, vix, {"S&P 500": pd.Series(6000 * np.exp(np.cumsum(night)), known)}), "intraday": svc._intraday_inputs()}

    day = svc.cal.next_trading_days(idx.index[-1].date(), 1)[0]

    def path(is_open):
        monkeypatch.setattr(svc.cal, "now", lambda: datetime(day.year, day.month, day.day, 12 if is_open else 8, 20, tzinfo=IST))
        fc = svc.forecast(inputs=inputs)
        return fc, np.log([p["q50"] for p in fc["daily"]["path"]])
    shut, a = path(False)
    base = shut["daily"]["base_close"]
    up = a[0] - np.log(base)
    skill = shut["daily"]["skill"]
    assert up > 0.008 and skill[1]["shrink"] > skill[5]["shrink"] and skill[1]["shrink"] > 0.3
    drift = np.diff(a)
    assert np.abs(drift).max() < 0.15 * up and a[4] - np.log(base) > 0.9 * up   # the rise is still there five sessions on
    assert shut["spot"] == base and shut["headline"]["rows"][0]["median_change_pct"] == 100 * (shut["daily"]["path"][0]["q50"] / base - 1)
    assert shut["open"]["gap_pct"] > 1 and shut["open"]["level"] > base          # and most of it will be in the opening price
    widths = [np.log(p["q95"] / p["q05"]) for p in shut["daily"]["path"]]
    assert all(b > a for a, b in zip(widths, widths[1:]))
    # in the session the forecast starts from the price now: last night is in it, and says nothing about tomorrow
    live, b = path(True)
    assert "open" not in live and np.allclose(np.diff(b), drift[: len(b) - 1], atol=1e-9)
