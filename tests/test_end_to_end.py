"""Full pipeline against the synthetic markets: one engine cycle per market
(India and US), then every API route."""
from datetime import date, datetime

import pytest
from fastapi.testclient import TestClient

from quantscreener.api import create_app
from quantscreener.data.base import NSE, NYSE
from quantscreener.engine import Engine

BARS = {"IN": 75, "US": 78}
CAL = {"IN": NSE, "US": NYSE}


@pytest.fixture(scope="module")
def client():
    eng = Engine()
    for d in eng.desks.values():
        d._last["backtest"] = 1e18  # skip the slow background backtests here
    eng.cycle()
    with TestClient(create_app(eng, start_loop=False)) as c:
        yield c


def test_markets(client):
    r = client.get("/api/markets").json()
    assert r["default"] == "IN" and [m["id"] for m in r["markets"]] == ["IN", "US"]
    us = r["markets"][1]
    assert us["currency_symbol"] == "$" and us["tz"] == "America/New_York" and us["has_options"] is False
    assert us["index_name"] == "S&P 500" and us["bars_per_session"] == 78
    assert client.get("/api/forecast?market=XX").status_code == 404


@pytest.mark.parametrize("mid", ["IN", "US"])
def test_forecast_shape(client, mid):
    fc = client.get(f"/api/forecast?market={mid}").json()
    assert fc["market"] == mid
    assert fc["spot"] > 0 and len(fc["daily"]["path"]) == 10 and len(fc["intraday"]["path"]) == BARS[mid]
    rows = fc["headline"]["rows"]
    assert len(rows) == 3
    for r in rows:
        assert r["low90"] <= r["low50"] <= r["median"] <= r["high50"] <= r["high90"]
    # bands widen with horizon
    p = fc["daily"]["path"]
    assert p[-1]["q95"] - p[-1]["q05"] > p[1]["q95"] - p[1]["q05"]
    # every forecast point sits inside that exchange's own sessions
    cal = CAL[mid]
    for pt in fc["intraday"]["path"]:
        t = datetime.fromtimestamp(pt["t"], cal.tz)
        assert cal.is_trading_day(t.date()) and cal.open <= t.time() < cal.close_time(t.date())
    for pt in p:
        d = datetime.fromtimestamp(pt["t"], cal.tz)
        assert cal.is_trading_day(d.date()) and d.time() == cal.close_time(d.date())
    # scheduled events ahead, each with the session whose close it moves first
    assert isinstance(fc["events"], list)
    for e in fc["events"]:
        assert cal.is_trading_day(date.fromisoformat(e["session"])) and e["name"] and e["when"]
        assert mid == "IN" or e["region"] == "US"


def test_nifty_alias_and_options_are_india_only(client):
    assert client.get("/api/nifty/forecast").json()["market"] == "IN"
    o = client.get("/api/options").json()
    assert o["summary"]["max_pain"] and o["strategies"] and o["lot_size"] == 65
    dk = o["desk"]  # the desk's rule, and the events before this expiry
    assert dk["max_sessions"] == 2 and dk["active"] == (1 <= dk["sessions_to_expiry"] <= 2)
    assert isinstance(dk["events"], list)
    assert "India" in client.get("/api/options?market=US").json()["error"]
    ot = client.get("/api/option-trades").json()  # paper trades of the top strategy
    assert ot["summary"]["open"] == len(ot["open"]) and all(t["expiry"] >= t["entry_date"] for t in ot["open"])
    assert "India" in client.get("/api/option-trades?market=US").json()["error"]
    assert client.get("/api/market").json()["flows"] and client.get("/api/market?market=US").json()["flows"] is None
    us_cues = {c["name"] for c in client.get("/api/market?market=US").json()["cues"]}
    assert {"S&P 500", "Nasdaq Composite", "Dow Jones", "VIX"} <= us_cues


@pytest.mark.parametrize("mid,n", [("IN", 40), ("US", 80)])
def test_screener_and_stock(client, mid, n):
    s = client.get(f"/api/screener?market={mid}").json()
    assert s["market"] == mid and len(s["rows"]) >= n
    top = s["rows"][0]
    assert top["score"] >= s["rows"][-1]["score"]
    assert top["stop_loss"] < top["price"] <= top["entry_high"] + 1e-6
    assert any(r.get("earnings_date") for r in s["rows"])
    d = client.get(f"/api/stock/{top['symbol']}").json()  # market detected from the symbol
    assert d["market"] == mid and d["forecast"]["10"]["q05"] < d["forecast"]["10"]["q95"]
    nxt = [date.fromisoformat(x) for x in d["next_sessions"]]  # that exchange's sessions, holidays skipped
    assert len(nxt) == 15 and all(CAL[mid].is_trading_day(x) for x in nxt) and nxt == sorted(nxt)
    rep = client.post(f"/api/stock/{top['symbol']}/report").json()
    assert rep["by"] == "rules" and top["symbol"] in rep["text"] and rep["market"] == mid
    if mid == "IN":  # the Yahoo symbol opens the same page, screener row included
        d2 = client.get(f"/api/stock/{top['symbol']}.NS").json()
        assert d2["symbol"] == top["symbol"] and d2["screen"]["score"] == top["score"]


def test_news_alerts_status(client):
    for mid in ("IN", "US"):
        n = client.get(f"/api/news?market={mid}").json()
        assert n["market"] == mid and n["items"]
        st = client.get(f"/api/status?market={mid}").json()
        assert st["status"] == "ok" and st["data_mode"] == "synthetic" and st["market"] == mid
        assert isinstance(client.get(f"/api/track-record?market={mid}").json(), dict)
        sig = client.get(f"/api/signals?market={mid}").json()  # buy signals become paper trades
        buys = [r for r in client.get(f"/api/screener?market={mid}").json()["rows"] if "buy" in r["signal"].lower()]
        assert sig["summary"]["open"] == len(sig["open"]) >= len(buys)
        assert {r["symbol"] for r in buys} <= {o["symbol"] for o in sig["open"]}
        assert all(o["market"] == mid and o["entry"] > 0 for o in sig["open"])
    assert isinstance(client.get("/api/alerts").json(), list)
    assert client.post("/api/alerts/test").json()["delivered"] == ["browser"]
    assert client.get("/").status_code == 200


@pytest.mark.parametrize("mid", ["IN", "US"])
def test_follow_up_and_closes(client, mid):
    f = client.get(f"/api/followup?market={mid}").json()
    assert f["market"] == mid and isinstance(f["signals"], list) and "open" in f["record"]
    for x in f["signals"]:
        assert x["action"] in ("exit", "watch", "hold", "closed") and x["text"]
    c = client.get(f"/api/closes?market={mid}").json()
    n = len(c["dates"])
    assert n > 60 and len(c["index"]) == n and all(len(v) == n for v in c["closes"].values())
    assert set(c["groups"]) <= set(c["closes"]) and len(c["closes"]) >= 40
