"""CI helper: start the app on live data, wait for every market's first refresh,
then call each endpoint the dashboard uses and print a one-line summary of
what came back. Exit code is 0 unless the server never became ready."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8000"
AUTH = {"Authorization": "Basic " + base64.b64encode(
    f"admin:{os.environ.get('APP_PASSWORD', '')}".encode()).decode()}


def get(path: str, auth: bool = True, timeout: float = 120) -> tuple[int, bytes]:
    req = urllib.request.Request(BASE + path, headers=AUTH if auth else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, f"{type(e).__name__}: {e}".encode()


def first_event(path: str, timeout: float = 10) -> str:
    req = urllib.request.Request(BASE + path, headers=AUTH)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.readline().decode().strip()
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def money(x) -> str:
    return "-" if x is None else f"{x:,.2f}"


def summarize(path: str, body: bytes) -> str:
    try:
        d = json.loads(body)
    except ValueError:
        return f"{len(body)} bytes"
    try:
        if path.startswith("/api/status"):
            data = d.get("data") or {}
            y, st, op = data.get("yahoo") or {}, data.get("stream") or {}, data.get("options") or {}
            return (f"status={d.get('status')} mode={d.get('data_mode')} cycle={d.get('cycle_seconds')}s "
                    f"yahoo_paused={y.get('paused_seconds')}s rate_limits={y.get('rate_limit_hits')} "
                    f"stream={st} options={op.get('source')} error={d.get('last_error')}")
        if path.startswith("/api/forecast"):
            rows = d["headline"]["rows"]
            head = "; ".join(f"{r['name']} {money(r['median'])} ({r['median_change_pct']:+.2f}%, 90% "
                             f"{r['low90']:,.0f}-{r['high90']:,.0f}, P(up) {100 * r['p_up']:.0f}%)" for r in rows)
            return f"spot {money(d.get('spot'))} source={d.get('data_source')} open={d.get('market_open')} | {head}"
        if path.startswith("/api/options"):
            if "error" in d:
                return d["error"]
            sm = d["summary"]
            top = d["strategies"][0] if d.get("strategies") else {}
            return (f"expiry {sm.get('expiry')} PCR {sm.get('pcr_oi')} max pain {sm.get('max_pain')} "
                    f"view {d.get('vol_view')} | best: {top.get('name')} EV {top.get('expected_pnl_per_lot')}")
        if path.startswith("/api/screener"):
            rows = d["rows"]
            top = ", ".join(f"{r['symbol']} {r['score'] or 0:.0f} {r['signal']}" for r in rows[:5])
            return f"{len(rows)} stocks, ranking {(d.get('ranking') or {}).get('as_of')} from {(d.get('ranking') or {}).get('source')} | top: {top}"
        if path.startswith("/api/portfolio"):
            o = d.get("orders") or {}
            return f"rated {d.get('rated')}; {len(d.get('holdings') or [])} holdings, {len(o.get('buy') or [])} to buy on {o.get('for')}, {len(o.get('sell') or [])} to sell; tested {((d.get('tested') or {}).get('book') or {}).get('a_year_pct')}% a year"
        if path.startswith("/api/evidence"):
            return f"{d.get('from')} to {d.get('to')}, {d.get('companies')} companies, parts: {', '.join(k for k, v in d.items() if isinstance(v, (dict, list)))}"
        if path.startswith("/api/picks"):
            x = d.get("latest") or {}
            return f"latest list {x.get('date')}: {', '.join(p['symbol'] for p in x.get('picks') or []) or '-'}; stats {json.dumps(d.get('stats'))[:200]}"
        if path.startswith("/api/swing"):
            return f"{len(d.get('setups') or [])} dips among {d.get('considered')} strong stocks: {', '.join(x['symbol'] for x in d.get('setups') or [])[:200]}"
        if path.startswith("/api/followup"):
            return f"{len(d.get('signals') or [])} signals followed; record {json.dumps(d.get('record'))[:200]}; before the ranking {json.dumps(d.get('old_record'))[:200]}"
        if path.startswith("/api/closes"):
            return f"{len(d.get('closes') or {})} stocks x {len(d.get('dates') or [])} closes, events for {len(d.get('events') or {})} stocks, {len(body) / 1e6:.1f} MB"
        if path.startswith("/api/news"):
            items = d.get("items") or []
            return f"{len(items)} headlines; sentiment {d.get('sentiment')} | " + " / ".join(
                i.get("title", "")[:70] for i in items[:3])
        if path.startswith("/api/signals"):
            return f"summary {d.get('summary')} open {len(d.get('open') or [])}"
        if path.startswith("/api/backtests"):
            if "status" in d:
                return str(d["status"])
            res = (d.get("index") or {}).get("results") or {}
            return f"index: {', '.join(res) or '-'}; screener: {', '.join(list(d.get('screener') or {})[:8]) or '-'}"
        if path.startswith("/api/stock/"):
            if "error" in d:
                return d["error"]
            row, fund = d.get("screen") or {}, d.get("fundamentals") or {}
            return (f"{d.get('symbol')} {fund.get('longName', '')}: {len(d.get('history') or [])} bars, "
                    f"{len(fund)} fundamentals, score {row.get('score')}, {row.get('signal')}, price {row.get('price')}, "
                    f"fair value {row.get('fair_value')}, {len(d.get('news') or [])} news items")
        if path.startswith("/api/markets"):
            return ", ".join(f"{m.get('id')} {m.get('name')}" for m in d.get("markets", []))
        if path.startswith("/api/market"):
            cues = d.get("cues") or {}
            return f"{len(cues) if hasattr(cues, '__len__') else cues} cues; flows {d.get('flows')}"
    except Exception as e:
        return f"(unexpected shape: {type(e).__name__}: {e}) {str(d)[:300]}"
    return str(d)[:300]


def main() -> int:
    env = dict(os.environ, PORT="8000", HOST="127.0.0.1")
    proc = subprocess.Popen([sys.executable, "-m", "quantscreener", "serve"], env=env,
                            stdout=sys.stderr, stderr=sys.stderr)
    try:
        t0, ready, failed = time.time(), {}, {}
        while time.time() - t0 < 900:
            code, body = get("/api/health", auth=False, timeout=5)
            if code == 200:
                ready = json.loads(body).get("ready") or {}
                for m in [m for m, ok in ready.items() if not ok and m not in failed]:
                    c, b = get(f"/api/status?market={m}", timeout=10)
                    st = json.loads(b) if c == 200 else {}
                    if st.get("status") == "error":  # its first refresh failed; it retries later
                        failed[m] = st.get("last_error") or "(no message)"
                if ready and all(ok or m in failed for m, ok in ready.items()):
                    break
            if proc.poll() is not None:
                print(f"server exited with code {proc.returncode}")
                return 1
            time.sleep(5)
        print(f"ready after {time.time() - t0:.0f}s: {ready}")
        for m, err in failed.items():
            print(f"{m} first refresh FAILED:\n{err}")
        if not ready or not any(ready.values()):
            return 1
        code, _ = get("/api/status", auth=False)
        print(f"{code} /api/status without the password (401 expected)")
        paths = ["/", "/api/markets"]
        for m in ready:
            paths += [f"/api/status?market={m}", f"/api/forecast?market={m}", f"/api/screener?market={m}",
                      f"/api/news?market={m}", f"/api/market?market={m}", f"/api/signals?market={m}",
                      f"/api/backtests?market={m}", f"/api/portfolio?market={m}",
                      f"/api/evidence?market={m}", f"/api/picks?market={m}", f"/api/swing?market={m}", f"/api/followup?market={m}", f"/api/closes?market={m}"]
            if m == "IN":
                paths += ["/api/options?market=IN", "/api/stock/RELIANCE.NS"]
            if m == "US":
                paths += ["/api/stock/AAPL"]
        for p in paths:
            t = time.time()
            code, body = get(p)
            print(f"{code} {p} ({time.time() - t:.1f}s) {summarize(p, body) if code == 200 else body[:200]!r}")
        print(f"SSE /api/stream first line: {first_event('/api/stream')}")
        if os.environ.get("SCREENSHOT_DIR"):
            try:
                sys.path.insert(0, os.path.dirname(__file__))
                from screenshots import take
                shots = take(BASE, os.environ.get("APP_PASSWORD", ""), os.environ["SCREENSHOT_DIR"])
                print(f"screenshots: {len(shots)} saved")
            except Exception as e:  # screenshots are a nice-to-have
                print(f"screenshots failed: {type(e).__name__}: {e}")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(30)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
