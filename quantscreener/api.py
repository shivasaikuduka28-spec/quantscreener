"""HTTP API + dashboard. Run with `python -m quantscreener serve`.

Market-scoped routes take ?market=IN or ?market=US (default: the first market
in the MARKETS setting). /api/nifty/forecast is kept as an alias of
/api/forecast?market=IN.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import math
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .engine import DISCLAIMER, Engine, MarketDesk

WEB = Path(__file__).resolve().parent.parent / "web"


def _clean(o):
    """Make NaN/inf JSON-safe and drop numpy types."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            o = o.item()
        except Exception:
            pass
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    return o


def J(o) -> JSONResponse:
    return JSONResponse(_clean(o))


def create_app(engine: Engine | None = None, start_loop: bool = True) -> FastAPI:
    eng = engine or Engine()

    @asynccontextmanager
    async def lifespan(app):
        eng.notifier.bind_loop(asyncio.get_running_loop())
        if start_loop:
            eng.start()
        yield
        eng.stop()

    app = FastAPI(title="QuantScreener", version="0.2.0", lifespan=lifespan)
    app.state.engine = eng

    def authorized(header: str) -> bool:
        if not header.lower().startswith("basic "):
            return False
        try:
            user, _, pw = base64.b64decode(header[6:], validate=True).decode("utf-8").partition(":")
        except (binascii.Error, UnicodeDecodeError):
            return False
        # compare both parts in constant time
        return secrets.compare_digest(user.encode(), eng.s.app_username.encode()) & \
            secrets.compare_digest(pw.encode(), eng.s.app_password.encode())

    @app.middleware("http")
    async def login(request: Request, call_next):
        if eng.s.app_password and request.url.path != "/api/health" \
                and not authorized(request.headers.get("authorization", "")):
            return Response("Login required", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="QuantScreener", charset="UTF-8"'})
        return await call_next(request)

    @app.get("/api/health")
    def health():
        """Open (no login) for the host's health checks: liveness and readiness only."""
        return {"ok": True, "ready": {m: bool(d.state.get("updated_at")) for m, d in eng.desks.items()}}

    def D(market: str | None) -> MarketDesk:
        try:
            return eng.desk(market)
        except KeyError:
            raise HTTPException(404, f"unknown market {market!r}; enabled: {', '.join(eng.desks)}")

    def need(d: MarketDesk, key: str):
        v = d.state.get(key)
        if v is None:
            raise HTTPException(503, f"{d.m.id} {key} not ready yet: the first refresh is still running")
        return v

    @app.get("/api/markets")
    def markets():
        return J({"default": eng.default, "markets": [d.summary() for d in eng.desks.values()]})

    @app.get("/api/status")
    def status(market: str | None = None):
        d = D(market)
        s = d.state
        out = {k: s.get(k) for k in ("status", "updated_at", "next_refresh", "market_open", "cycle_seconds",
                                     "last_error")}
        data = eng.p.status() if hasattr(eng.p, "status") else None
        out.update({"market": d.m.id, "data_mode": eng.p.name, "data": data, "disclaimer": DISCLAIMER,
                    "ranking": d.ranking_state(),
                    "llm": {"grok": eng.llm.has_grok, "claude": eng.llm.has_claude, "last_error": eng.llm.last_error,
                            "outages": eng.llm.outages()},
                    "channels": eng.notifier.channels, "markets": [x.summary() for x in eng.desks.values()]})
        return J(out)

    @app.get("/api/forecast")
    def forecast(market: str | None = None):
        return J(need(D(market), "forecast"))

    @app.get("/api/nifty/forecast")
    def nifty_forecast():
        return J(need(D("IN"), "forecast"))

    @app.get("/api/options")
    def options(market: str | None = None):
        d = D(market)
        if not d.m.has_options:
            return J({"error": f"Options analytics cover the Nifty (India) only; the {d.m.name} side is equity-only."})
        return J(d.state.get("options") or {"error": "option chain unavailable (NSE blocked or market data missing)"})

    @app.get("/api/market")
    def cues(market: str | None = None):
        d = D(market)
        return J({"market": d.m.id, "cues": d.state.get("cues"), "flows": d.state.get("flows")})

    @app.get("/api/screener")
    def screener(market: str | None = None):
        d = D(market)
        if not d.screener.last:
            raise HTTPException(503, f"{d.m.id} screener not ready yet")
        return J(d.screener.last)

    @app.get("/api/stock/{sym}")
    async def stock(sym: str, market: str | None = None):
        d = eng.desk_for_symbol(sym, market) if market is None else D(market)
        return J(await asyncio.to_thread(d.stock_detail, sym))

    @app.post("/api/stock/{sym}/report")
    async def report(sym: str, market: str | None = None):
        d = eng.desk_for_symbol(sym, market) if market is None else D(market)
        return J(await asyncio.to_thread(d.analyst_report, sym))

    @app.get("/api/news")
    def news(market: str | None = None):
        d = D(market)
        return J({"market": d.m.id, **d.news.snapshot()})

    @app.get("/api/alerts")
    def alerts(market: str | None = None):
        if market:
            D(market)
        return J(eng.store.alerts(market=market.upper() if market else None))

    @app.post("/api/alerts/test")
    def test_alert():
        d = eng.notifier.send("QuantScreener test alert", "If you can read this, notifications work.", tags=["test"])
        return J({"delivered": d})

    @app.get("/api/backtests")
    def backtests(market: str | None = None):
        d = D(market)
        return J(d.state.get("backtests") or eng.store.get(f"backtests:{d.m.id}")
                 or {"status": "running, check back in a few minutes"})

    @app.get("/api/signals")
    def signals(market: str | None = None):
        d = D(market)
        rec = eng.store.signal_record(d.m.id)
        rec["open"] = eng.store.open_signals(d.m.id)
        return J(rec)

    @app.get("/api/option-trades")
    def option_trades(market: str | None = None):
        d = D(market or "IN")
        if not d.m.has_options:
            return J({"error": f"Options cover the Nifty (India) only; the {d.m.name} side is equity-only."})
        rec = eng.store.option_trade_record(d.m.id)
        rec["open"] = eng.store.open_option_trades(d.m.id)
        rec["backtest"] = eng.store.get(f"options_backtest:{d.m.id}")  # real NSE closing prices
        return J(rec)

    @app.get("/api/track-record")
    def track(market: str | None = None):
        d = D(market)
        return J(eng.store.track_record(d.m.index_symbol))

    @app.get("/api/costs")
    def costs():
        """What the product is spending: LLM calls, hosting and fixed costs."""
        return J(eng.costs())

    @app.get("/api/followup")
    def follow_up(market: str | None = None):
        """Every published signal still open or closed lately: why it moved and what to do now."""
        return J(D(market).follow_up())

    @app.get("/api/closes")
    def closes(market: str | None = None):
        """Recent daily closes of the universe, for the page's "stock you own" check."""
        return J(D(market).closes())

    @app.get("/api/swing")
    def swing_setups(market: str | None = None):
        """Strong stocks after a sharp dip, and what buying such dips was worth in the tests."""
        return J(D(market).swing_setups())

    @app.get("/api/portfolio")
    def portfolio(market: str | None = None):
        """The model portfolio: trades for the next open, holdings, its paper record and the tested one."""
        return J(D(market).portfolio())

    @app.get("/api/evidence")
    def evidence(market: str | None = None):
        """What the ranking and its labels did on NSE's files since 2012."""
        return J(D(market).evidence())

    @app.get("/api/picks")
    def picks(market: str | None = None):
        """Today's picks (made before the open, never edited) and how earlier picks did."""
        return J(D(market).daily_picks())

    @app.get("/api/benchmarks")
    def benchmarks(market: str | None = None):
        """Other forecasts of the same index closes and stocks, and how each scored."""
        return J(D(market).benchmark_report())

    @app.post("/api/refresh")
    async def refresh(market: str | None = None):
        if market:
            d = D(market)
            await asyncio.to_thread(d.cycle)
            return J({"ok": True, "market": d.m.id, "updated_at": d.state.get("updated_at")})
        await asyncio.to_thread(eng.cycle)
        return J({"ok": True, "updated_at": {m: d.state.get("updated_at") for m, d in eng.desks.items()}})

    @app.get("/api/stream")
    async def stream(request: Request):
        q = eng.notifier.subscribe()

        async def gen():
            try:
                yield "event: hello\ndata: {}\n\n"
                while not await request.is_disconnected():
                    try:
                        msg = await asyncio.wait_for(q.get(), timeout=20)
                        yield f"event: {msg['event']}\ndata: {json.dumps(_clean(msg['data']))}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                eng.notifier.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
