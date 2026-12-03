"""Full pipeline against the synthetic market: one engine cycle, then every API route."""
import pytest
from fastapi.testclient import TestClient

from quantscreener.api import create_app
from quantscreener.engine import Engine


@pytest.fixture(scope="module")
def client():
    eng = Engine()
    eng._last["backtest"] = 1e18  # skip the slow background backtests here
    eng.cycle()
    with TestClient(create_app(eng, start_loop=False)) as c:
        yield c


def test_forecast_shape(client):
    fc = client.get("/api/nifty/forecast").json()
    assert fc["spot"] > 0 and len(fc["daily"]["path"]) == 10 and len(fc["intraday"]["path"]) == 75
    rows = fc["headline"]["rows"]
    assert len(rows) == 3
    for r in rows:
        assert r["low90"] <= r["low50"] <= r["median"] <= r["high50"] <= r["high90"]
    # bands widen with horizon
    p = fc["daily"]["path"]
    assert p[-1]["q95"] - p[-1]["q05"] > p[1]["q95"] - p[1]["q05"]


def test_options_and_market(client):
    o = client.get("/api/options").json()
    assert o["summary"]["max_pain"] and o["strategies"] and o["lot_size"] == 65
    assert client.get("/api/market").json()["cues"]


def test_screener_and_stock(client):
    s = client.get("/api/screener").json()
    assert len(s["rows"]) >= 40
    top = s["rows"][0]
    assert top["score"] >= s["rows"][-1]["score"]
    assert top["stop_loss"] < top["price"] <= top["entry_high"] + 1e-6
    d = client.get(f"/api/stock/{top['symbol']}").json()
    assert d["forecast"]["10"]["q05"] < d["forecast"]["10"]["q95"]
    rep = client.post(f"/api/stock/{top['symbol']}/report").json()
    assert rep["by"] == "rules" and top["symbol"] in rep["text"]


def test_news_alerts_status(client):
    assert client.get("/api/news").json()["items"]
    assert isinstance(client.get("/api/alerts").json(), list)
    st = client.get("/api/status").json()
    assert st["status"] == "ok" and st["data_mode"] == "synthetic"
    assert client.post("/api/alerts/test").json()["delivered"] == ["browser"]
    assert client.get("/").status_code == 200
