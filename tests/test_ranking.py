"""The live ranking must be the tested one: same models, same signals, same day."""
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from quantscreener.config import Settings
from quantscreener.data.base import IST
from quantscreener.equity import factors as fx
from quantscreener.equity import ranking as rk
from quantscreener.markets import get_markets
from quantscreener.storage import Store


def india():
    return get_markets(Settings(synthetic=True, universe="nifty50"), "IN")["IN"]


def market(n=80, t=700, seed=0, end="2026-12-24"):
    """Fake market with plenty of history, on real NSE session dates."""
    rng = np.random.default_rng(seed)
    cal = india().cal
    days, d = [], date.fromisoformat(end)
    while len(days) < t:
        days.append(d)
        d = cal.previous_trading_day(d)
    idx = pd.DatetimeIndex(days[::-1])
    r = rng.normal(0.0004, 0.009, t)[:, None] * rng.uniform(0.6, 1.5, n) + rng.normal(0, 1, (t, n)) * rng.uniform(0.01, 0.03, n)
    c = 100 * np.exp(np.cumsum(r, 0))
    f = lambda x: pd.DataFrame(x, index=idx, columns=[f"S{i:02d}" for i in range(n)])
    o = c * np.exp(-r * 0.5)
    v = rng.lognormal(12, 1, (t, n))
    return {"open": f(o), "high": f(np.maximum(o, c) * 1.004), "low": f(np.minimum(o, c) * 0.996), "close": f(c), "volume": f(v),
            "value": f(v * c), "raw_close": f(c)}


def test_composite_is_the_average_of_two_ideas():
    """Unknown signals are left out of the average, and a stock with too few is not ranked."""
    rng = np.random.default_rng(1)
    F = {k: fx.ranks(pd.DataFrame(rng.normal(size=(2, 40)))).to_numpy(copy=True) for k in rk.STEADY + rk.MOMENTUM}
    F["mom_resid"][0, 3] = np.nan                # one blank: still ranked
    for k in rk.STEADY[:3]:
        F[k][0, 5] = np.nan                      # only two of five known: not ranked
    c = rk.composite(F)
    assert np.isfinite(c["rank"][0, 3]) and np.isnan(c["rank"][0, 5]) and np.isfinite(c["rank"][1]).all()
    steady = np.mean([F[k][1] for k in rk.STEADY], axis=0)
    momentum = np.mean([F[k][1] for k in rk.MOMENTUM], axis=0)
    want = pd.Series(pd.Series(steady).rank(pct=True) + pd.Series(momentum).rank(pct=True)).rank(pct=True)
    assert np.allclose(c["rank"][1], want)
    assert c["rank"][1].max() == 1.0


def test_live_window_gives_the_tested_ranking():
    """The study ranks with years of history behind each day; live there are 760 sessions."""
    p = market(t=1000)
    names = list(p["close"].columns)
    full = fx.features(p)
    day = p["close"].index[-1]
    tested = rk.composite({k: fx.ranks(full[k].loc[[day]]) for k in rk.STEADY + rk.MOMENTUM})
    live = rk.describe({k: v.tail(rk.SESSIONS) for k, v in p.items()}, None, names)
    a, b = pd.Series(100 * tested["rank"][0], index=names), pd.Series({s: r["rank"] for s, r in live.items()})
    assert (a - b).abs().max() < 0.06  # rounding only
    x = live[names[0]]
    c = p["close"][names[0]]
    assert x["year_pct"] == pytest.approx(100 * (c.iloc[-1] / c.iloc[-251] - 1), abs=0.06)
    assert x["from_high_pct"] == pytest.approx(100 * (c.iloc[-1] / c.iloc[-250:].max() - 1), abs=0.06)


def test_events_behind_the_plans():
    p = market(t=700)
    idx = p["close"].index
    # S05 collapses on ten times its usual value six sessions ago; S07 jumps on its results two sessions ago
    for s, k, move in (("S05", -6, 0.85), ("S07", -3, 1.12)):
        for c in ("open", "high", "low", "close", "raw_close"):
            p[c].loc[idx[k]:, s] *= move
        p["value"].loc[idx[k], s] *= 10
    days = pd.DataFrame({"date": [idx[-3], idx[-1]], "symbol": ["S07", "S08"]})
    out = rk.describe(p, None, list(p["close"].columns), days)
    assert out["S05"]["fell"]["date"] == idx[-6].date().isoformat() and out["S05"]["fell"]["pct"] < -8
    assert "fell" not in out["S06"]
    r = out["S07"]["results"]
    assert r["known"] == idx[-2].date().isoformat() and r["sessions_ago"] == 1 and r["move"] > 2
    assert "results" not in out["S08"]  # its second day hasn't traded yet


def _prices(p):
    out = {}
    for s in p["close"].columns:
        df = pd.DataFrame({c: p[c][s] for c in ("open", "high", "low", "close", "volume")})
        df.index = pd.DatetimeIndex([pd.Timestamp(d).tz_localize(IST) for d in df.index])
        out[s] = df
    return out


def test_ranker_runs_once_a_session(tmp_path, monkeypatch):
    m = india()
    store = Store(str(tmp_path / "t.db"))
    r = rk.Ranker(store, m)
    px = _prices(market())
    # during Thursday's session the last finished one is Wednesday's, and today's forming bar is left out
    now = datetime(2026, 12, 24, 11, 0, tzinfo=IST)
    rec = r.refresh(px, now)
    assert rec["as_of"] == "2026-12-23" and rec["source"] == "the app's own prices" and rec["n"] == 80
    calls = []
    r._own = lambda *a: calls.append(a) or None
    assert r.refresh(px, now) == rec and not calls  # nothing new: served from the store
    # after the close there is a new session, and it stands through Christmas and the weekend
    r2 = rk.Ranker(store, m)
    late = datetime(2026, 12, 24, 22, 0, tzinfo=IST)
    rec2 = r2.refresh(px, late)
    assert rec2["as_of"] == "2026-12-24"
    monday = datetime(2026, 12, 28, 8, 30, tzinfo=IST)
    assert r2.refresh(px, monday)["as_of"] == "2026-12-24" and r2.behind(monday) == 0
    assert r2.behind(datetime(2026, 12, 30, 18, 0, tzinfo=IST)) == 3 == rk.STALE  # Monday, Tuesday and Wednesday are missing
    # a ranking made by another rule is not served
    monkeypatch.setattr(rk, "VERSION", "next year's rule")
    r3 = rk.Ranker(store, m)
    assert r3.refresh(px, datetime(2026, 12, 28, 8, 30, tzinfo=IST))["version"] == "next year's rule"


def test_ranker_prefers_nse_and_waits_for_its_file(tmp_path):
    """Right after the close NSE's file isn't out: keep the old ranking, take
    our own prices only late in the evening."""
    m = india()
    store = Store(str(tmp_path / "t.db"))
    px = _prices(market())
    r = rk.Ranker(store, m, tmp_path)
    r.RETRY = 0
    seen = []

    def nse(follow, want):
        seen.append(want)
        return {"as_of": "2026-12-23", "source": "NSE's daily files", "version": rk.VERSION, "n": 1, "rows": {}}
    r._nse = nse
    first = r.refresh(px, datetime(2026, 12, 24, 16, 0, tzinfo=IST))
    assert first["as_of"] == "2026-12-23" and seen == [date(2026, 12, 24)]
    assert r.refresh(px, datetime(2026, 12, 24, 18, 0, tzinfo=IST))["source"] == "NSE's daily files"
    own = r.refresh(px, datetime(2026, 12, 24, 21, 30, tzinfo=IST))
    assert own["as_of"] == "2026-12-24" and own["source"] == "the app's own prices"
