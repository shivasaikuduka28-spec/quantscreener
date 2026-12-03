"""The live connectors can't reach the network in CI, so their parsing is
tested against canned payloads shaped like the real Yahoo/NSE responses."""
import pandas as pd

from quantscreener.data.base import IST
from quantscreener.data.live import LiveProvider, NSEClient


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


def test_live_history_and_quote(monkeypatch):
    lp = LiveProvider.__new__(LiveProvider)
    from quantscreener.data.live import _TTLCache
    lp._yf, lp._cache, lp._nse = _FakeYF(), _TTLCache(), None
    d = lp.history("RELIANCE", "1d", "1mo")
    assert list(d.columns) == ["open", "high", "low", "close", "volume"] and str(d.index.tz) == "Asia/Kolkata"
    q = lp.quote("RELIANCE")
    # prev close must be the last daily close strictly before the intraday session's date (Dec 2 = 102)
    assert q.price == 106.0 and q.prev_close == 102.0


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
