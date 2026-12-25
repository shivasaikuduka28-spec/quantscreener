"""`python -m quantscreener check`: every probe reports, failures come with the right advice."""
import numpy as np
import pandas as pd

import quantscreener.data.live as live
import quantscreener.data.stream as stream
from quantscreener import doctor
from quantscreener.config import Settings


class _Provider:
    def __init__(self, **kw):
        self.last_error = None

    def history(self, sym, interval, period):
        if sym == "^INDIAVIX":
            self.last_error = "ConnectionError: refused. See https://curl.se/libcurl/c/libcurl-errors.html first"
            return pd.DataFrame()
        n = 2000 if interval == "1d" else 3000
        idx = pd.date_range("2016-01-04", periods=n, freq="B" if interval == "1d" else "5min", tz="Asia/Kolkata")
        return pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": np.linspace(100, 200, n),
                             "volume": 1.0}, index=idx)

    def fundamentals(self, sym):
        return {f"field{i}": i for i in range(12)}

    def status(self):
        return {"yahoo": {"paused_seconds": 0}}


class _NSE:
    def option_chain(self, symbol):
        return None  # blocked, as on most servers

    def fii_dii(self):
        return {"date": "03-Dec-2026", "fii_net": -1234.5, "dii_net": 2345.0}


class _Stream:
    def __init__(self):
        self.ticks = {}

    def watch(self, syms):
        self.ticks = {s: {"price": 100.0} for s in syms}

    def last(self, s):
        return self.ticks.get(s)

    def status(self):
        return {"connected": True, "symbols": len(self.ticks), "messages": 4}

    def close(self):
        pass


def test_check_reports_every_source_with_advice(monkeypatch):
    monkeypatch.setattr(live, "LiveProvider", _Provider)
    monkeypatch.setattr(live, "NSEClient", _NSE)
    monkeypatch.setattr(stream, "YahooStream", _Stream)
    monkeypatch.setattr(doctor, "_feed", lambda url: 0 if "moneycontrol" in url else 25)
    monkeypatch.setattr(doctor, "_bhavcopy", lambda cal: lambda: ("fail", "HTTP 403"))  # no network in tests
    s = Settings(_env_file=None, data_mode="live", markets="IN,US", app_password="", ntfy_topic="",
                 xai_api_key="", anthropic_api_key="", upstox_analytics_token="")
    lines = []
    rows = doctor.run(settings=s, stream_seconds=1, log=lines.append)
    by = {r["check"]: r for r in rows}
    assert by["Nifty 50 daily (Yahoo)"]["status"] == "ok"
    assert by["RELIANCE.NS fundamentals (Yahoo)"]["status"] == "ok"
    assert by["AAPL daily (Yahoo)"]["status"] == "ok"
    assert by["Nifty 50 5-minute (Yahoo)"]["status"] in ("ok", "warn")  # warn if run while NSE is open
    assert by["India VIX (Yahoo)"]["status"] == "fail"
    assert "curl.se" not in by["India VIX (Yahoo)"]["detail"]
    assert by["Streaming quotes (Yahoo)"]["status"] == "ok"
    assert by["Nifty option chain (NSE website)"]["status"] == "fail"
    assert by["FII/DII flows (NSE website)"]["status"] == "ok"
    assert by["Nifty option chain (Upstox)"]["status"] == "off"
    assert by["News feeds (IN)"]["status"] == "ok"  # 7 of 9 feeds answered
    assert by["Grok (xAI)"]["status"] == "off"
    assert by["Phone alerts"]["status"] == "off"
    assert by["Dashboard password"]["status"] == "warn"
    assert by["NSE holidays on file"]["status"] in ("ok", "warn")  # warns in December until next year's list is in
    assert by["Scheduled events on file"]["status"] in ("ok", "warn") and "Fed meetings to" in by["Scheduled events on file"]["detail"]
    text = "\n".join(lines)
    assert by["F&O bhavcopy (NSE archive)"]["status"] == "fail" and "home connection" in text
    assert "Set UPSTOX_ANALYTICS_TOKEN" in text  # the NSE failure comes with the fix
    assert "APP_PASSWORD is empty" in text
    assert all(r["status"] in doctor.MARK for r in rows)


def test_grok_check_notices_an_account_without_credit(monkeypatch):
    """xAI lists its models to an account that can't call them: in December 2026 the
    check said "key works" for two weeks while every call was refused."""
    import httpx
    s, asked, answer = Settings(_env_file=None, xai_api_key="k", xai_model="big", xai_fast_model="fast"), [], [402]
    monkeypatch.setattr(httpx, "get", lambda url, **kw: httpx.Response(200, json={"data": [{"id": "big"}, {"id": "fast"}]}))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: (asked.append(kw["json"]), httpx.Response(answer[0], json={}))[1])
    status, detail = doctor._grok(s)()
    assert status == "fail" and "out of credit" in detail and "console.x.ai" in detail
    assert asked[0]["model"] == "fast" and asked[0]["max_tokens"] == 1  # as cheap as a call gets
    answer[0] = 200
    assert doctor._grok(s)()[0] == "ok"
    answer[0] = 503
    assert doctor._grok(s)()[0] == "warn"
