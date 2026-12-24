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


def test_cost_report_totals_and_projection(tmp_path):
    from quantscreener import costs
    st = Store(str(tmp_path / "t.db"))
    s = _s(cost_fixed_monthly="VPS:6, bad, Domain:1.5")
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    for d in range(1, 11):  # $0.50 a day for ten days
        st.log_llm({"ts": datetime(2026, 12, d, 9, tzinfo=timezone.utc).isoformat(), "provider": "xai", "model": "grok-4",
                    "purpose": "news scoring", "cost_usd": 0.5, "input_tokens": 1000, "output_tokens": 100, "searches": 1})
    st.put("platform:github", {"runs": 300, "minutes": 900, "cost_usd": 0.0, "note": "free"})
    r = costs.report(st, s, usd_inr=90.0, now=now)
    assert r["totals"]["llm_month_to_date_usd"] == 5.0
    assert [f["name"] for f in r["platform"]["fixed"]] == ["VPS", "Domain"]
    assert abs(r["totals"]["month_to_date_usd"] - (5.0 + 7.5 * 10.5 / 31)) < 1e-6
    # last 7 days averaged 0.5 x 6 / 7 a day; 20.5 days left
    assert abs(r["totals"]["projected_month_usd"] - (5.0 + 3.0 / 7 * 20.5 + 7.5)) < 1e-6
    assert r["llm"]["by_purpose"][0]["calls"] == 10 and r["llm"]["by_purpose"][0]["searches"] == 10


def test_fast_model_falls_back_when_not_offered(tmp_path, monkeypatch):
    sent = []

    class R:
        def __init__(self, code, data=None, text=""):
            self.status_code, self._d, self.text = code, data, text

        def json(self):
            return self._d

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(self.status_code)

    def post(url, headers, json, timeout):
        sent.append(json["model"])
        if json["model"] == "gone-fast":
            return R(404, text='{"error": "The model gone-fast does not exist"}')
        return R(200, {"model": json["model"], "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                       "choices": [{"message": {"content": "{\"ok\": 1}"}}]})

    monkeypatch.setattr(client.httpx, "post", post)
    st = Store(str(tmp_path / "db.sqlite"))
    a = LLM(_s(xai_model="main", xai_fast_model="gone-fast"), st)
    assert a.grok("s", "u", want_json=True, fast=True) == "{\"ok\": 1}"
    assert sent == ["gone-fast", "main"]
    assert a.grok("s", "u", fast=True) and sent[-1] == "main"  # remembers the fast model is gone
    assert [r["model"] for r in st.llm_usage("2000-01-01")] == ["main", "main"]


def _answers(monkeypatch, codes):
    """xAI answers with these status codes, in order (the last one repeats)."""
    sent = []

    class R:
        text = "account problem"

        def __init__(self, code):
            self.status_code = code

        def json(self):
            return {"model": "m", "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "{\"ok\": 1}"}]}],
                    "choices": [{"message": {"content": "{\"ok\": 1}"}}]}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(self.status_code)

    def post(url, **kw):
        sent.append(url)
        return R(codes[min(len(sent), len(codes)) - 1])
    monkeypatch.setattr(client.httpx, "post", post)
    return sent


def test_out_of_credit_stops_the_calls_until_an_hourly_probe(tmp_path, monkeypatch):
    from quantscreener import costs
    from quantscreener.alerts import outage_alerts
    sent = _answers(monkeypatch, [402, 402, 200])
    st = Store(str(tmp_path / "t.db"))
    s = _s(llm_max_calls_per_hour=100)
    a = LLM(s, st)
    assert a.grok("s", "u", live_search=True) is None and len(sent) == 1  # no second try through the other endpoint
    assert a.grok("s", "u") is None and len(sent) == 1
    b = LLM(s, st)  # the next scheduled run is a new process
    assert b.grok("s", "u") is None and len(sent) == 1 and "out of credit" in b.blocked
    o = b.outages()
    assert o[0]["provider"] == "xai" and o[0]["status"] == 402
    key, kind, title, body, _, _ = outage_alerts(o, None, datetime.now(timezone.utc))[0]
    assert kind == "system" and "out of credit" in title and "console.x.ai" in body
    assert costs.report(st, s, outages=o)["llm"]["outages"] == o

    def an_hour_passes():
        x = st.get("llm:outage:xai")
        st.put("llm:outage:xai", {**x, "last_try": (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()})
    since = o[0]["since"]
    an_hour_passes()
    c = LLM(s, st)
    assert c.grok("s", "u") is None and len(sent) == 2 and c.outages()[0]["since"] == since  # one probe, still off
    assert c.grok("s", "u") is None and len(sent) == 2
    an_hour_passes()
    d = LLM(s, st)
    assert d.grok("s", "u") == '{"ok": 1}' and not d.outages() and not LLM(s, st).outages()  # credit is back
    assert d.grok("s", "u") and len(sent) == 4


def test_a_server_error_is_not_an_outage(tmp_path, monkeypatch):
    sent = _answers(monkeypatch, [500, 200])
    a = LLM(_s(), Store(str(tmp_path / "t.db")))
    assert a.grok("s", "u") is None and not a.outages()
    assert a.grok("s", "u") and len(sent) == 2
