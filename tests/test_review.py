"""Shock detection and news-aware fair-value reviews."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

from quantscreener.equity import review
from quantscreener.storage import Store


def _prices(n=320, shock_at=None, size=-0.12, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2025-09-01", periods=n)
    rm = rng.normal(0.0003, 0.01, n)
    rs = 1.1 * rm + rng.normal(0, 0.012, n)
    if shock_at is not None:
        rs[n - shock_at] += size
    mkt = pd.Series(100 * np.exp(np.cumsum(rm)), idx)
    c = pd.Series(50 * np.exp(np.cumsum(rs)), idx)
    return pd.DataFrame({"close": c}), mkt


def test_planted_drop_is_found_and_measured_against_the_market():
    df, mkt = _prices(shock_at=3)
    calm, _ = _prices(seed=1)
    s = review.detect_shocks({"NVDA": df, "CALM": calm}, mkt)
    assert "NVDA" in s and "CALM" not in s
    sh = s["NVDA"]
    assert sh["kind"] == "drop" and sh["z"] <= -3 and sh["sessions_ago"] == 2
    assert sh["excess_pct"] < -8


def test_a_jump_is_a_shock_too():
    df, mkt = _prices(shock_at=5, size=0.15)
    assert review.detect_shocks({"X": df}, mkt)["X"]["kind"] == "jump"


def test_llm_answer_is_bounded_and_classified():
    r = review.clean_review({"classification": "Structural (export curbs)", "intrinsic_value_impact_pct": -400,
                             "confidence": 7, "evidence": ["a", {"claim": "b", "source": "Reuters"}]})
    assert r["classification"] == "structural"
    assert r["intrinsic_value_impact_pct"] == -60 and r["confidence"] == 1
    assert r["evidence"][1]["source"] == "Reuters"
    assert review.clean_review({"classification": "??"})["classification"] == "unclear"


SHOCK = {"kind": "drop", "date": "2026-12-03", "z": -4.1, "move_pct": -8.0, "excess_pct": -9.5, "sessions_ago": 2}


def test_unexplained_drop_never_raises_the_value():
    out = review.apply(150.0, 160.0, 120.0, SHOCK, None)
    assert out["fair_value"] == 120.0 and out["valuation_status"] == "review_needed"
    assert out["valuation_flag"] == "unexplained_shock"
    assert review.apply(100.0, 60.0, 140.0, SHOCK, None)["fair_value"] == 100.0


def test_structural_review_cuts_fair_value_by_impact_times_confidence():
    rev = {"classification": "structural", "intrinsic_value_impact_pct": -20, "confidence": 0.5,
           "analyst_target_stale": True, "cause": "export restrictions", "shock_sig": "drop:2026-12-03"}
    out = review.apply(150.0, 160.0, 120.0, SHOCK, rev)
    assert abs(out["fair_value"] - 135.0) < 1e-9  # the whole base x (1 - 20% x 0.5)
    assert out["valuation_flag"] == "structural_hit" and "export" in out["valuation_note"]


def test_temporary_drop_with_intact_value_is_a_possible_overreaction():
    rev = {"classification": "temporary", "intrinsic_value_impact_pct": -2, "confidence": 0.8,
           "analyst_target_stale": False, "cause": "sector sell-off", "shock_sig": "drop:2026-12-03"}
    out = review.apply(150.0, 160.0, 120.0, SHOCK, rev)
    assert out["valuation_flag"] == "possible_overreaction"
    assert abs(out["fair_value"] - 150 * (1 - 0.016)) < 1e-9


def test_review_of_an_older_shock_doesnt_count_for_a_new_one():
    rev = {"classification": "noise", "intrinsic_value_impact_pct": 0, "confidence": 0.9,
           "analyst_target_stale": False, "cause": "", "shock_sig": "drop:2026-11-01"}
    assert review.apply(150.0, 160.0, 120.0, SHOCK, rev)["valuation_status"] == "review_needed"


class FakeLLM:
    has_grok, has_claude, available = True, False, True

    def task(self, purpose, market=None):
        from contextlib import nullcontext
        return nullcontext()

    def __init__(self):
        self.calls = 0

    def grok(self, system, user, **kw):
        self.calls += 1
        assert kw.get("live_search")
        return ('Found it. {"cause": "new export licence rule", "classification": "structural", '
                '"intrinsic_value_impact_pct": -12, "confidence": 0.7, "analyst_target_stale": true, '
                '"evidence": [{"claim": "rule announced", "source": "example.com", "date": "2026-12-03"}]}')


def test_reviewer_caches_and_redoes_on_a_new_shock(tmp_path):
    now = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    news = SimpleNamespace(items={"a": {"id": "a", "title": "NVDA falls on export rule", "symbols": ["NVDA"],
                                        "impact": 0.9, "published": now - timedelta(hours=3), "source": "x"}})
    llm, store = FakeLLM(), Store(str(tmp_path / "t.db"))
    rv = review.ValuationReviewer(llm, store, news, SimpleNamespace(id="US", name="US", currency="USD"), None)
    screen = {"rows": [{"symbol": "NVDA", "name": "NVIDIA", "price": 129.0}, {"symbol": "AAPL", "price": 200.0}]}
    assert rv.run(screen, {"NVDA": SHOCK}, now, budget=1) == 1  # the shocked stock goes first
    got = rv.cached(["NVDA", "AAPL"], now)
    assert list(got) == ["NVDA"] and got["NVDA"]["classification"] == "structural"
    assert got["NVDA"]["by"].startswith("grok")
    rv.run(screen, {"NVDA": SHOCK}, now, budget=1)  # NVDA is current, so AAPL is next
    assert llm.calls == 2 and "AAPL" in rv.cached(["AAPL"], now)
    assert not rv.needs_review("NVDA", SHOCK, now + timedelta(hours=1))
    assert rv.needs_review("NVDA", {**SHOCK, "date": "2026-12-07"}, now)
    assert rv.needs_review("NVDA", SHOCK, now + timedelta(hours=25))
    assert rv.cached(["NVDA"], now + timedelta(days=8)) == {}


def test_material_news_jumps_the_queue_even_outside_the_top_picks(tmp_path):
    now = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    news = SimpleNamespace(items={"b": {"id": "b", "title": "TCS wins large deal", "symbols": ["TCS"],
                                        "impact": 0.8, "published": now - timedelta(hours=1), "source": "x"}})
    rv = review.ValuationReviewer(FakeLLM(), Store(str(tmp_path / "t.db")), news,
                                  SimpleNamespace(id="IN", name="India", currency="INR"), None)
    rows = [{"symbol": f"S{i}"} for i in range(12)] + [{"symbol": "TCS"}]
    assert rv.pick(rows, {}, now, budget=2) == ["TCS", "S0"]
    rv.store.put(rv.key("TCS"), {"news_sig": rv._news_sig("TCS"), "shock_sig": "none", "generated_at": now.isoformat()})
    assert not rv.has_new_news("TCS") and "TCS" not in rv.pick(rows, {}, now, budget=20)


def test_review_alert_reports_the_cut_once():
    from quantscreener import alerts
    now = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    v = {"classification": "structural", "cause": "Export curbs on its top chips.", "intrinsic_value_impact_pct": -12,
         "confidence": 0.7, "generated_at": now.isoformat(), "watch": ["licence approvals"]}
    row = {"symbol": "NVDA", "price": 129.0, "fair_value_base": 150.0, "fair_value": 137.4, "valuation_status": "reviewed",
           "valuation_flag": "structural_hit", "review": v, "shock": SHOCK}
    m = SimpleNamespace(id="US", currency_symbol="$")
    (key, kind, title, body, prio, _), = alerts.review_alerts({"rows": [row]}, None, m, now)
    assert "structural hit" in title and "$150.00 -> $137.40" in body and prio == "high"
    assert alerts.review_alerts({"rows": [row]}, None, m, now + timedelta(days=2)) == []
    assert alerts.review_alerts({"rows": [{**row, "valuation_flag": None, "review": {**v, "intrinsic_value_impact_pct": -2}}]},
                                None, m, now) == []
