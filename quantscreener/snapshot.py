"""Publish the dashboard as a static website (GitHub Pages).

A scheduled job runs `python -m quantscreener snapshot site`. That command
refreshes every market once (sending any alerts that are due, the morning
brief included), optionally reruns the daily backtests, then saves each API
response the dashboard reads as a JSON file next to a copy of the dashboard.
The page then reads those files instead of a live server (`STATIC` in
web/app.js). The job keeps the database between runs, so the track record,
paper trades and alert de-duplication carry on from one run to the next.
"""
from __future__ import annotations

import logging
import re
import shutil
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("quantscreener.snapshot")
WEB = Path(__file__).resolve().parent.parent / "web"
SAFE = re.compile(r"^[A-Za-z0-9.\-]+$")  # symbols that make plain file names


def file_for(path: str) -> str:
    """The snapshot file for an API path, matching staticPath() in web/app.js."""
    base, _, query = path.partition("?")
    market = dict(kv.split("=", 1) for kv in query.split("&") if "=" in kv).get("market")
    name = base.removeprefix("/api/").replace("/", "_")
    return f"api/{name}{'-' + market if market else ''}.json"


def build(eng, out: str | Path, backtests: bool = False, stocks: int = 12, log_=print) -> dict:
    from fastapi.testclient import TestClient

    from .api import create_app

    out = Path(out)
    t0 = time.time()
    summary = {"markets": {}, "files": 0}
    if backtests:
        eng.store.put("backtests_tried", datetime.now(timezone.utc).isoformat())  # read by .github/scripts/backtests_due.py
    for mid, d in eng.desks.items():
        t = time.time()
        try:
            d.cycle()
            summary["markets"][mid] = f"refreshed in {time.time() - t:.0f}s"
        except Exception:
            summary["markets"][mid] = "refresh FAILED"
            log_(f"{mid} refresh failed:\n{traceback.format_exc()}")
        if backtests:
            t = time.time()
            d._backtests()  # walk-forward backtests and, for India, the options desk on NSE prices
            log_(f"{mid} backtests in {time.time() - t:.0f}s")
    from . import costs
    gh = costs.github_usage()  # only inside GitHub Actions
    if gh:
        eng.store.put("platform:github", gh)
    if out.exists():
        shutil.rmtree(out)
    (out / "api").mkdir(parents=True)
    shutil.copytree(WEB, out / "static")
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace('<html lang="en">', '<html lang="en" data-static="1">', 1).replace('"/static/', '"static/')
    (out / "index.html").write_text(html, encoding="utf-8")
    (out / ".nojekyll").write_text("")

    headers = {}
    if eng.s.app_password:
        import base64
        tok = base64.b64encode(f"{eng.s.app_username}:{eng.s.app_password}".encode()).decode()
        headers["Authorization"] = f"Basic {tok}"
    paths = ["/api/markets", "/api/alerts", "/api/costs"]
    for mid, d in eng.desks.items():
        q = f"?market={mid}"
        paths += [f"/api/{p}{q}" for p in ("status", "forecast", "market", "news", "backtests", "track-record", "benchmarks", "picks", "portfolio", "evidence", "swing", "followup", "closes",
                                          "signals", "screener")]
        if d.m.has_options:
            paths += [f"/api/options{q}", f"/api/option-trades{q}"]
        rows = (d.screener.last or {}).get("rows", [])
        # full stock pages: the overall top, each segment's top half-dozen, today's picks and
        # the model portfolio (for the rest the page shows what the screener knows)
        syms = [r["symbol"] for r in rows[:stocks]]
        for seg in ("large", "mid", "small"):
            syms += [r["symbol"] for r in rows if r.get("segment") == seg][:6]
        latest = (d.picks.get(d.picks.days()[0]) or {}) if d.picks.days() else {}
        syms += [p["symbol"] for p in latest.get("picks", [])]
        pf = d.state.get("portfolio") or {}
        syms += [x["symbol"] for x in (pf.get("holdings") or []) + ((pf.get("orders") or {}).get("buy") or [])]
        paths += [f"/api/stock/{s}{q}" for s in dict.fromkeys(syms) if SAFE.match(s)]
    with TestClient(create_app(eng, start_loop=False)) as c:
        for p in paths:
            r = c.get(p, headers=headers)
            if r.status_code != 200:
                log_(f"{r.status_code} {p}: skipped")
                continue
            (out / file_for(p)).write_bytes(r.content)
            summary["files"] += 1
    summary["built_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary["seconds"] = round(time.time() - t0)
    return summary
