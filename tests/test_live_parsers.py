"""The live connectors can't reach the network in CI, so their parsing is
tested against canned payloads shaped like the real Yahoo/NSE responses."""
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from quantscreener.data import base
from quantscreener.data.base import IST
from quantscreener.data.live import LiveProvider, NSEClient, _since_open


class _FakeTicker:
    def __init__(self, sym):
        self.sym = sym

    def history(self, period, interval, auto_adjust, prepost):
        if interval == "1d":
            idx = pd.date_range("2026-11-30", periods=4, freq="D", tz=IST)
            return pd.DataFrame({"Open": [1, 2, 3, 4.0], "High": [2, 3, 4, 5.0], "Low": [0.5, 1, 2, 3.0],
                                 "Close": [100, 101, 102, 103.0], "Volume": [10, 10, 10, 10]}, index=idx)
        idx = pd.date_range("2026-12-03 09:15", periods=3, freq="5min", tz="Asia/Kolkata")
        return pd.DataFrame({"Open": [103, 104, 105.0], "High": [104, 105, 106.0], "Low": [102, 103, 104.0],
                             "Close": [104, 105, 106.0], "Volume": [1, 1, 1]}, index=idx)


class _FakeYF:
    Ticker = _FakeTicker


class _FakeTickerUS:
    def __init__(self, sym):
        self.sym = sym

    def history(self, period, interval, auto_adjust, prepost):
        tz = "America/New_York"
        if interval == "1d":
            idx = pd.date_range("2026-11-30", periods=4, freq="D", tz=tz)
            return pd.DataFrame({"Open": [1, 2, 3, 4.0], "High": [2, 3, 4, 5.0], "Low": [0.5, 1, 2, 3.0],
                                 "Close": [200, 201, 202, 203.0], "Volume": [10, 10, 10, 10]}, index=idx)
        idx = pd.date_range("2026-12-03 09:30", periods=3, freq="5min", tz=tz)
        return pd.DataFrame({"Open": [203, 204, 205.0], "High": [204, 205, 206.0], "Low": [202, 203, 204.0],
                             "Close": [204, 205, 206.5], "Volume": [1, 1, 1]}, index=idx)


def _lp(yf, tmp_path=None, **kw):
    return LiveProvider(settings=_NoSettings(), yf_module=yf, cache_dir=tmp_path or "", nse=False, **kw)


class _NoSettings:
    yahoo_stream = False
    upstox_analytics_token = ""


def test_live_history_and_quote():
    lp = _lp(_FakeYF())
    d = lp.history("RELIANCE.NS", "1d", "1mo")
    assert list(d.columns) == ["open", "high", "low", "close", "volume"] and str(d.index.tz) == "Asia/Kolkata"
    q = lp.quote("RELIANCE.NS")
    # prev close must be the last daily close strictly before the intraday session's date (Dec 2 = 102)
    assert q.price == 106.0 and q.prev_close == 102.0


def test_live_us_symbols_keep_new_york_time():
    class YF:
        Ticker = _FakeTickerUS
    lp = _lp(YF())
    d = lp.history("AAPL", "5m", "5d")
    assert str(d.index.tz) == "America/New_York" and d.index[0].hour == 9 and d.index[0].minute == 30
    q = lp.quote("AAPL")
    assert q.price == 206.5 and q.prev_close == 202.0  # Dec 2 close, the last session before Dec 3


# ---------------------------------------------------------------- Yahoo resilience
class _RateLimit(Exception):
    pass


class _CountingYF:
    """Fake yfinance: daily bars ending at `self.last_day`, counts requests,
    can fail or rate-limit on demand, and can re-adjust history (dividend)."""

    class exceptions:
        YFRateLimitError = _RateLimit

    def __init__(self):
        self.calls: list[tuple] = []
        self.mode = "ok"
        self.end = pd.Timestamp("2026-12-03", tz=IST)
        self.scale = 1.0
        yf = self

        class T:
            def __init__(self, sym):
                self.sym = sym

            def history(self, period, interval, auto_adjust, prepost):
                yf.calls.append((self.sym, interval, period))
                if yf.mode == "rate":
                    raise _RateLimit("Too Many Requests. Rate limited. Try after a while.")
                if yf.mode == "fail":
                    raise RuntimeError("connection reset")
                days = {"1mo": 22, "5y": 1250, "10y": 2500}.get(period, 22)
                # second resolution, as yfinance builds its index under pandas 3
                idx = pd.bdate_range(end=yf.end.tz_localize(None), periods=days).tz_localize(IST).as_unit("s")
                base = len(pd.bdate_range("2017-01-01", yf.end.tz_localize(None))) - len(idx)
                close = [(100.0 + base + i) * yf.scale for i in range(len(idx))]
                return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close,
                                     "Volume": [1.0] * len(idx)}, index=idx)
        self.Ticker = T


def test_one_series_serves_every_period(tmp_path):
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    long = lp.history("^NSEI", "1d", "10y")
    short = lp.history("^NSEI", "1d", "1mo")
    assert len(yf.calls) == 1  # the 1-month request is a slice of the 10-year series
    assert short.index[-1] == long.index[-1] and len(short) < 30 < len(long)


def test_a_bar_from_before_the_open_is_not_a_session(tmp_path, monkeypatch):
    """At 09:07 on 28 December 2026 Yahoo already had a bar for the day, made from the morning auction."""
    yf, clock = _CountingYF(), {}
    monkeypatch.setattr(base, "now_ist", lambda: clock["now"])
    at = lambda h, m: clock.update(now=datetime(2026, 12, 3, h, m, tzinfo=IST))
    lp = _lp(yf, tmp_path)
    age = lambda sym, minutes: lp._series[(sym, "1d")].update(fetched=time.time() - 60 * minutes)
    at(9, 7)
    assert lp.history("TCS.NS", "1d", "5y").index[-1].date() == date(2026, 12, 2)
    assert lp.history("^NSEI", "1d", "5y").index[-1].date() == date(2026, 12, 2)
    # ten minutes later the market is open: young as they are, those prices are out of date
    at(9, 17)
    age("TCS.NS", 10)
    n = len(yf.calls)
    assert lp.history("TCS.NS", "1d", "5y").index[-1].date() == date(2026, 12, 3) and len(yf.calls) == n + 1
    age("TCS.NS", 1)
    lp.history("TCS.NS", "1d", "1y")
    assert len(yf.calls) == n + 1  # fetched since the open
    # Yahoo down at that moment: the old prices, and not a request for every caller
    yf.mode = "fail"
    age("^NSEI", 10)
    for _ in range(4):
        assert lp.history("^NSEI", "1d", "5y").index[-1].date() == date(2026, 12, 2)
    assert len(yf.calls) == n + 2
    # later in the day the usual fifteen minutes count again
    yf.mode = "ok"
    at(11, 0)
    age("TCS.NS", 10)
    lp.history("TCS.NS", "1d", "5y")
    assert len(yf.calls) == n + 2


def test_futures_and_holidays_keep_their_bars(monkeypatch):
    monkeypatch.setattr(base, "now_ist", lambda: datetime(2026, 12, 3, 8, 30, tzinfo=ZoneInfo("America/New_York")).astimezone(IST))
    ny, ist = (pd.DatetimeIndex(["2026-12-03"], tz=z) for z in ("America/New_York", "Asia/Kolkata"))
    assert _since_open("AAPL", ny) == (date(2026, 12, 3), -3600.0) and _since_open("^GSPC", ny)[1] < 0
    assert _since_open("ES=F", ny) is None and _since_open("INR=X", pd.DatetimeIndex(["2026-12-03"], tz="Europe/London")) is None
    assert _since_open("TCS.NS", ist)[1] > 0
    monkeypatch.setattr(base, "now_ist", lambda: datetime(2026, 12, 25, 8, 30, tzinfo=IST))
    assert _since_open("TCS.NS", ist) is None  # Christmas: no session


def test_failures_serve_the_last_good_data(tmp_path):
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    good = lp.history("TCS.NS", "1d", "5y")
    yf.mode = "fail"
    lp._series[("TCS.NS", "1d")]["fetched"] -= 10_000  # cache expired
    again = lp.history("TCS.NS", "1d", "5y")
    assert len(again) == len(good) and again["close"].iloc[-1] == good["close"].iloc[-1]
    n = len(yf.calls)
    lp.history("TCS.NS", "1d", "5y")
    assert len(yf.calls) == n  # a failure is not retried on every call


def test_rate_limit_pauses_all_requests(tmp_path):
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    lp.history("INFY.NS", "1d", "5y")
    yf.mode = "rate"
    lp._series[("INFY.NS", "1d")]["fetched"] -= 10_000
    stale = lp.history("INFY.NS", "1d", "5y")
    assert len(stale) > 1000 and lp._gate.cooling() > 0
    n = len(yf.calls)
    assert lp.history("HDFCBANK.NS", "1d", "5y").empty  # nothing cached and Yahoo is paused
    assert len(yf.calls) == n  # paused: no request was sent
    assert lp.status()["yahoo"]["rate_limit_hits"] == 1


def test_unreachable_yahoo_trips_a_pause(tmp_path):
    yf = _CountingYF()
    yf.mode = "fail"
    lp = _lp(yf, tmp_path)
    for i in range(25):
        lp.history(f"S{i}.NS", "1d", "5y")
    assert len(yf.calls) == 20 and lp._gate.cooling() > 0  # 20 failures, then no more requests


def test_refresh_fetches_only_recent_bars_and_merges(tmp_path):
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    first = lp.history("^GSPC", "1d", "10y")
    yf.end = pd.Timestamp("2026-12-04", tz=IST)
    lp._series[("^GSPC", "1d")]["fetched"] -= 10_000
    after = lp.history("^GSPC", "1d", "10y")
    assert yf.calls[-1] == ("^GSPC", "1d", "1mo")  # incremental
    assert len(after) == len(first) + 1 and after.index[-1].day == 4


def test_readjusted_history_triggers_a_full_download(tmp_path):
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    first = lp.history("ITC.NS", "1d", "5y")
    yf.scale = 0.97  # a dividend re-adjusted every past close
    lp._series[("ITC.NS", "1d")]["fetched"] -= 10_000
    d = lp.history("ITC.NS", "1d", "5y")
    assert yf.calls[-2:] == [("ITC.NS", "1d", "1mo"), ("ITC.NS", "1d", "5y")]
    assert abs(d["close"].iloc[0] - 0.97 * first["close"].iloc[0]) < 1e-9  # old bars replaced, not mixed


def test_a_session_yahoo_blanks_is_kept(tmp_path):
    """On 29 December 2026 Yahoo had an empty bar for the day before for 102 of 301 stocks. 17 of
    them lost the session: their weekly download of the whole history came just then."""
    yf = _CountingYF()
    lp = _lp(yf, tmp_path)
    day = lambda d: pd.Timestamp(f"2026-12-{d:02d}", tz=IST)
    had = lp.history("TITAN.NS", "1d", "5y")
    ask, blank = yf.Ticker.history, {day(3)}

    def history(self, **kw):
        df = ask(self, **kw)
        df.loc[df.index.isin(blank), ["Open", "High", "Low", "Close"]] = np.nan
        return df
    yf.Ticker.history = history

    def again(whole=False):
        lp._series[("TITAN.NS", "1d")].update(fetched=time.time() - 10_000, **({"full": 0.0} if whole else {}))
        return lp.history("TITAN.NS", "1d", "5y")
    assert again().index[-1] == day(3)                    # the few last bars, merged
    got = again(whole=True)                               # the whole history
    assert yf.calls[-1][2] == "5y" and got.index[-1] == day(3) and got["close"].iloc[-1] == had["close"].iloc[-1]
    # still blank the next day, and a 1:2 split has re-adjusted the past: our bar joins the new prices
    yf.end, yf.scale = day(4), 0.5
    got = again()
    assert yf.calls[-1][2] == "5y" and list(got.index[-3:]) == [day(2), day(3), day(4)] and got.index.is_unique
    assert got["close"].iloc[-2] == pytest.approx(had["close"].iloc[-1] / 2) and got["high"].iloc[-2] == pytest.approx(had["high"].iloc[-1] / 2)
    # a bar for a day without a session (here a Saturday) is nothing to keep
    e = lp._series[("TITAN.NS", "1d")]
    e["df"] = pd.concat([e["df"], e["df"].iloc[[-1]].set_axis(pd.DatetimeIndex([day(5)]))])
    assert again(whole=True).index[-1] == day(4)


def test_disk_cache_survives_a_restart(tmp_path):
    yf = _CountingYF()
    first = _lp(yf, tmp_path).history("^NSEI", "1d", "10y")
    yf.mode = "fail"
    lp2 = _lp(yf, tmp_path)  # new process, Yahoo down
    lp2._series.clear()
    d = lp2.history("^NSEI", "1d", "10y")
    assert len(d) > 2000 and str(d.index.tz) == "Asia/Kolkata"
    # same bars and dates (a cache that misread the time unit put them all in 1970)
    assert d.index.equals(first.index) and d.index.is_unique
    assert np.allclose(d["close"].to_numpy(), first["close"].to_numpy())


def test_fundamentals_are_kept_and_reused(tmp_path):
    class T:
        info = {"longName": "Infosys", "sector": "Technology", "trailingPE": 25.0, "marketCap": 7e12}
        quarterly_income_stmt = None
    class YF:
        calls = 0
        def Ticker(self, sym):
            YF.calls += 1
            return T()
    lp = _lp(YF(), tmp_path)
    assert lp.fundamentals("INFY.NS")["trailingPE"] == 25.0
    T.info = {}  # Yahoo now answers with nothing
    lp2 = _lp(YF(), tmp_path)
    assert lp2.fundamentals("INFY.NS")["longName"] == "Infosys"  # from disk, still fresh


def test_streamed_price_is_used_when_fresh():
    class Stream:
        watched = []
        def watch(self, s):
            self.watched.append(s)
        def last(self, s):
            return {"price": 24123.5, "prev_close": 24000.0, "ts": pd.Timestamp("2026-12-03 10:01", tz=IST).timestamp()}
    lp = _lp(_FakeYF(), stream=Stream())
    q = lp.quote("^NSEI")
    assert q.price == 24123.5 and q.prev_close == 24000.0 and q.extra["source"] == "stream"
    assert abs(q.change_pct - 100 * (24123.5 / 24000 - 1)) < 1e-9 and Stream.watched == ["^NSEI"]


def test_yahoo_stream_decodes_and_resubscribes():
    from quantscreener.data.stream import YahooStream
    sent = []

    class WS:
        def __init__(self):
            self.msgs = ['{"type":"pricing","message":"AAPL"}']
        def send(self, m):
            sent.append(m)
        def recv(self, timeout=None):
            if self.msgs:
                return self.msgs.pop()
            st._stop.set()
            raise TimeoutError
        def close(self):
            pass
    decode = lambda b64: {"id": b64, "price": 201.5, "time": "1764773400000", "change": 1.5, "change_percent": 0.75}
    st = YahooStream(connect=lambda url: WS(), decode=decode)
    st.watch(["AAPL", "MSFT"])
    st._thread.join(5)
    t = st.last("AAPL")
    assert t["price"] == 201.5 and t["prev_close"] == 200.0 and t["ts"] == 1764773400.0
    assert '"subscribe": ["AAPL", "MSFT"]' in sent[0]


def test_rate_gate_throttles_and_backs_off():
    from quantscreener.data.cache import RateGate
    now = [0.0]
    slept = []
    g = RateGate(rate=2, burst=2, concurrency=2, base_cooldown=30, max_cooldown=100,
                 clock=lambda: now[0], sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    for _ in range(3):
        with g:
            pass
    assert slept and abs(sum(slept) - 0.5) < 1e-9  # third request waited for a token
    g.penalize()
    assert g.cooling() == 30
    now[0] += 31
    g.penalize()
    assert g.cooling() == 60  # doubled
    now[0] += 61
    g.ok()
    g.penalize()
    assert g.cooling() == 30  # reset after a success


# ---------------------------------------------------------------- Upstox
def _upstox_client(handler):
    import httpx
    from quantscreener.data.upstox import UpstoxClient
    return UpstoxClient("t", client=httpx.Client(base_url="https://api.upstox.com",
                                                 transport=httpx.MockTransport(handler)))


def test_upstox_option_chain_parses_the_documented_shape(monkeypatch):
    def leg(oi, prev_oi, ltp, iv, delta):
        return {"instrument_key": "NSE_FO|1", "market_data": {"ltp": ltp, "volume": 10, "oi": oi, "close_price": ltp,
                "bid_price": ltp - 0.5, "bid_qty": 75, "ask_price": ltp + 0.5, "ask_qty": 75, "prev_oi": prev_oi},
                "option_greeks": {"vega": 12.1, "theta": -9.8, "gamma": 0.0012, "delta": delta, "iv": iv, "pop": 48.2}}
    seen = []

    def handler(req):
        import httpx
        seen.append(dict(req.url.params))
        assert req.headers["Authorization"] == "Bearer t"
        if req.url.path == "/v2/option/contract":
            return httpx.Response(200, json={"status": "success", "data": [
                {"expiry": "2026-12-01", "strike_price": 24000}, {"expiry": "2026-12-08", "strike_price": 24000},
                {"expiry": "2026-12-15", "strike_price": 24000}]})
        return httpx.Response(200, json={"status": "success", "data": [
            {"expiry": "2026-12-08", "pcr": 1.1, "strike_price": 24100, "underlying_key": "NSE_INDEX|Nifty 50",
             "underlying_spot_price": 24010.5, "call_options": leg(2000, 1800, 70, 12.4, 0.42),
             "put_options": leg(900, 1000, 150, 13.1, -0.58)},
            {"expiry": "2026-12-08", "pcr": 1.3, "strike_price": 24000, "underlying_key": "NSE_INDEX|Nifty 50",
             "underlying_spot_price": 24010.5, "call_options": leg(1000, 950, 120, 12.1, 0.52),
             "put_options": leg(1500, 1430, 105, 12.9, -0.48)}]})
    c = _upstox_client(handler)
    import quantscreener.data.upstox as up
    monkeypatch.setattr(up, "now_ist", lambda: pd.Timestamp("2026-12-03 10:00", tz=IST).to_pydatetime())
    oc = c.option_chain("NIFTY")
    assert seen[-1] == {"instrument_key": "NSE_INDEX|Nifty 50", "expiry_date": "2026-12-08"}  # nearest future expiry
    assert oc["expiry"] == "08-Dec-2026" and oc["spot"] == 24010.5 and oc["source"] == "upstox"
    r = oc["rows"][0]
    assert r["strike"] == 24000 and r["ce_oi"] == 1000 and r["ce_chg_oi"] == 50 and r["pe_chg_oi"] == 70
    assert r["ce_iv"] == 12.1 and r["pe_ltp"] == 105 and r["ce_delta"] == 0.52


def test_upstox_failure_falls_back_to_nse():
    import httpx
    c = _upstox_client(lambda req: httpx.Response(401, json={"status": "error", "errors": [{"message": "Invalid token"}]}))

    class NSE:
        def option_chain(self, sym):
            return {"symbol": sym, "spot": 1.0, "expiry": "08-Dec-2026", "rows": [{"strike": 1.0}], "source": "nse"}
    lp = LiveProvider(settings=_NoSettings(), yf_module=_FakeYF(), cache_dir="", nse=NSE(), upstox=c)
    oc = lp.option_chain("NIFTY")
    assert oc["source"] == "nse" and "401" in lp.status()["options"]["upstox"]


def test_nse_option_chain_legacy_payload(monkeypatch):
    payload = {"records": {"underlyingValue": 24010.5, "expiryDates": ["08-Dec-2026", "15-Dec-2026"],
                           "timestamp": "03-Dec-2026 13:45:00", "data": [
        {"strikePrice": 24000, "expiryDate": "08-Dec-2026",
         "CE": {"openInterest": 1000, "changeinOpenInterest": 50, "impliedVolatility": 12.1, "lastPrice": 120, "totalTradedVolume": 9},
         "PE": {"openInterest": 1500, "changeinOpenInterest": 70, "impliedVolatility": 12.9, "lastPrice": 105, "totalTradedVolume": 7}},
        {"strikePrice": 24000, "expiryDate": "15-Dec-2026", "CE": {"openInterest": 1}, "PE": {"openInterest": 1}},
        {"strikePrice": 24100, "expiryDate": "08-Dec-2026", "CE": {"openInterest": 2000, "lastPrice": 70}}]}}
    c = NSEClient()
    monkeypatch.setattr(c, "_get", lambda path: None if "contract-info" in path else payload)
    oc = c.option_chain("NIFTY")
    assert oc["spot"] == 24010.5 and oc["expiry"] == "08-Dec-2026"
    assert [r["strike"] for r in oc["rows"]] == [24000.0, 24100.0]  # other expiries filtered out
    assert oc["rows"][0]["pe_oi"] == 1500 and oc["rows"][1]["pe_ltp"] == 0


def test_nse_fii_dii(monkeypatch):
    c = NSEClient()
    monkeypatch.setattr(c, "_get", lambda path: [
        {"category": "DII **", "date": "02-Dec-2026", "netValue": "1,234.5"},
        {"category": "FII/FPI **", "date": "02-Dec-2026", "netValue": "-987.6"}])
    f = c.fii_dii()
    assert f == {"date": "02-Dec-2026", "dii_net": 1234.5, "fii_net": -987.6}


def test_nse_company_events(monkeypatch):
    """Results dates come from board-meeting notices (their wording varies, and a
    fund-raising meeting isn't one); surveillance merges NSE's two lists."""
    from datetime import date
    asked = []
    feeds = {
        "/api/corporate-board-meetings": [
            {"bm_symbol": "SBIN", "bm_date": "05-Feb-2027", "bm_purpose": "Board Meeting Intimation",
             "bm_desc": "STATE BANK OF INDIA has informed the Exchange about Board Meeting to be held on 05-Feb-2027 to inter-alia "
                        "consider and approve the Unaudited Financial results of the Company for the Quarterly ended December 2026 ."},
            {"bm_symbol": "SBIN", "bm_date": "30-Jan-2027", "bm_purpose": "Fund Raising", "bm_desc": "To consider raising of funds"},
            {"bm_symbol": "INFY", "bm_date": "14-Jan-2027", "bm_purpose": "Results", "bm_desc": ""},
            {"bm_symbol": "INFY", "bm_date": "13-Jan-2027", "bm_purpose": "Financial Results/Dividend", "bm_desc": ""},
            {"bm_symbol": "OLD", "bm_date": "01-Dec-2026", "bm_purpose": "Results", "bm_desc": ""},
            {"bm_symbol": "BAD", "bm_date": None, "bm_purpose": "Results", "bm_desc": None}],
        "/api/reportASM": {"longterm": {"data": [{"symbol": "HIGHFLY", "survDesc": "Long Term ASM - Stage I"}]},
                           "shortterm": {"data": [{"symbol": "QUICK", "survDesc": None}]}},
        "/api/reportGSM": [{"symbol": "SHELL", "survDesc": "GSM stage 2"}],
    }

    def get(path):
        asked.append(path)
        return feeds.get(path.split("?")[0])
    c = NSEClient()
    monkeypatch.setattr(c, "_get", get)
    start, end = date(2026, 12, 24), date(2027, 2, 22)
    assert c.results_dates(start, end) == {"SBIN": "2027-02-05", "INFY": "2027-01-13"}
    assert "from_date=24-12-2026&to_date=22-02-2027" in asked[0]
    assert c.surveillance() == {"HIGHFLY": "Long Term ASM - Stage I", "QUICK": "Additional Surveillance Measure", "SHELL": "GSM stage 2"}

    # the provider asks once, and a list NSE refuses is missing, not empty
    lp = LiveProvider(settings=_NoSettings(), yf_module=_FakeYF(), cache_dir="", nse=c)
    assert set(lp.company_events()) == {"results", "surveillance"}
    n = len(asked)
    assert lp.company_events()["surveillance"]["SHELL"] and len(asked) == n
    feeds.pop("/api/corporate-board-meetings")
    fresh = LiveProvider(settings=_NoSettings(), yf_module=_FakeYF(), cache_dir="", nse=c)
    assert set(fresh.company_events()) == {"surveillance"}


def test_nse_filings(monkeypatch):
    from datetime import date
    c = NSEClient()
    monkeypatch.setattr(c, "_get", lambda path: [
        {"symbol": "IIFL", "an_dt": "23-Dec-2026 23:49:47", "desc": "Press Release", "attchmntFile": "https://nsearchives.nseindia.in/x.pdf",
         "attchmntText": "IIFL Finance Limited has informed the Exchange\r\nregarding a press release"},
        {"symbol": None, "an_dt": "23-Dec-2026 23:49:47"}, {"symbol": "X", "an_dt": "soon"}])
    rows = c.filings(date(2026, 12, 22), date(2026, 12, 23))
    assert len(rows) == 1 and rows[0]["symbol"] == "IIFL" and rows[0]["time"] == "2026-12-23T23:49:47+05:30"
    assert rows[0]["text"] == "IIFL Finance Limited has informed the Exchange regarding a press release"
    monkeypatch.setattr(c, "_get", lambda path: None)
    assert c.filings(date(2026, 12, 22), date(2026, 12, 23)) is None
