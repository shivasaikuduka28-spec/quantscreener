"""LLM spend: priced per call, logged, and capped across restarts."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from quantscreener.config import Settings
from quantscreener.llm import client
from quantscreener.llm.client import LLM, claude_cost, xai_cost
from quantscreener.storage import Store


def _s(**kw):
    return Settings(xai_api_key="k", **kw)


def test_xai_estimate_and_reported_cost():
    s = _s()
    u = {"prompt_tokens": 10_000, "completion_tokens": 1_000, "completion_tokens_details": {"reasoning_tokens": 1_000}}
    cost, basis, toks = xai_cost(u, s, tool_calls=2)
    assert basis == "estimate" and toks["output_tokens"] == 2_000 and toks["searches"] == 2
    assert abs(cost - (10_000 * 3 + 2_000 * 15) / 1e6 - 2 * 5 / 1000) < 1e-9
    cost2, basis2, _ = xai_cost({**u, "cost_in_usd_ticks": int(0.05 * client.TICKS_PER_USD)}, s)
    assert basis2 == "reported by xAI" and abs(cost2 - 0.05) < 1e-9
    # a reported figure wildly off our estimate is not trusted (unit mix-up)
    assert xai_cost({**u, "cost_in_usd_ticks": 5}, s)[1] == "estimate"


def test_claude_cost_counts_cache_and_searches():
    u = SimpleNamespace(input_tokens=1_000, cache_read_input_tokens=10_000, cache_creation_input_tokens=0,
                        output_tokens=500, server_tool_use=SimpleNamespace(web_search_requests=3))
    cost, _, toks = claude_cost(u, _s())
    assert abs(cost - (1_000 * 4 + 10_000 * 0.2 + 500 * 20) / 1e6 - 0.03) < 1e-9 and toks["searches"] == 3


def test_budget_survives_a_restart(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    s = _s(llm_daily_budget_usd=0.10, llm_max_calls_per_hour=100)
    a = LLM(s, st)
    assert a._allow()
    with a.task("news scoring", "IN"):
        a._record("xai", "grok-4", 0.12, "estimate", {"input_tokens": 1, "output_tokens": 1})
    b = LLM(s, st)  # a new process: the in-memory limiter is fresh, the database is not
    assert not b._allow() and "daily budget" in b.blocked
    row = st.llm_usage((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())[0]
    assert row["purpose"] == "news scoring" and row["market"] == "IN"


def test_hourly_limit_counts_failed_calls(tmp_path):
    st = Store(str(tmp_path / "t.db"))
    s = _s(llm_max_calls_per_hour=2)
    a = LLM(s, st)
    for _ in range(2):
        a._record("xai", "grok-4", 0.0, "failed", {}, ok=False)
    assert not LLM(s, st)._allow()
