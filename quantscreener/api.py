"""HTTP API + dashboard. Run with `python -m quantscreener serve`."""
from __future__ import annotations

import asyncio
import json
import math
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .engine import Engine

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

    app = FastAPI(title="QuantScreener", version="0.1.0", lifespan=lifespan)
    app.state.engine = eng

    def need(key):
        v = eng.state.get(key)
        if v is None:
            raise HTTPException(503, f"{key} not ready yet: the first refresh is still running")
        return v

    @app.get("/api/status")
    def status():
        s = eng.state
        return J({k: s.get(k) for k in ("status", "updated_at", "next_refresh", "market_open", "data_mode",
                                        "cycle_seconds", "llm", "channels", "last_error", "disclaimer")})

    @app.get("/api/nifty/forecast")
    def forecast():
        return J(need("forecast"))

    @app.get("/api/options")
    def options():
        return J(eng.state.get("options") or {"error": "option chain unavailable (NSE blocked or market data missing)"})

    @app.get("/api/market")
    def market():
        return J({"cues": eng.state.get("cues"), "flows": eng.state.get("flows")})

    @app.get("/api/screener")
    def screener():
        if not eng.screener.last:
            raise HTTPException(503, "screener not ready yet")
        return J(eng.screener.last)

    @app.get("/api/stock/{sym}")
    def stock(sym: str):
        return J(eng.stock_detail(sym))

    @app.post("/api/stock/{sym}/report")
    async def report(sym: str):
        return J(await asyncio.to_thread(eng.analyst_report, sym))

    @app.get("/api/news")
    def news():
        return J(eng.news.snapshot())

    @app.get("/api/alerts")
    def alerts():
        return J(eng.store.alerts())

    @app.post("/api/alerts/test")
    def test_alert():
        d = eng.notifier.send("QuantScreener test alert", "If you can read this, notifications work.", tags=["test"])
        return J({"delivered": d})

    @app.get("/api/backtests")
    def backtests():
        return J(eng.state.get("backtests") or eng.store.get("backtests") or {"status": "running, check back in a few minutes"})

    @app.get("/api/track-record")
    def track():
        return J(eng.store.track_record())

    @app.post("/api/refresh")
    async def refresh():
        await asyncio.to_thread(eng.cycle)
        return J({"ok": True, "updated_at": eng.state.get("updated_at")})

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
