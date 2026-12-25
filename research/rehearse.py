"""Dress rehearsal: this version of the app on the hosted app's saved state.

research.yml has fetched a copy of that state (track record, open signals, past
picks) and never writes it back. Each moment on the command line is one refresh,
run the way the deploy job runs it, one after the other on the copy. No alert
channel and no AI key is set, so nothing is sent or charged. Prints what the page
would say and whatever went wrong, then the page's data files (tar.xz in base64),
so that the site can be opened and looked at somewhere else.

    python research/rehearse.py now=backtests 2026-12-28T0820 2026-12-28T1040   (Indian time)

"=backtests" reruns the backtests in that refresh, as the first one of the evening does.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
from site_summary import lines as site_summary  # noqa: E402
OUT = ROOT / "run" / "rehearsal"
BLOB = 540_000  # characters of base64 the report has room for
seen_alert = 0


def load(site: Path, name: str):
    p = site / "api" / f"{name}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def cut(text, n=230) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n] + "…"


def num(x, d=1) -> str:
    return "-" if x is None else f"{x:,.{d}f}"


def refresh(when: str) -> Path:
    when, _, extra = when.partition("=")
    site = OUT / re.sub(r"[^0-9A-Za-z]", "-", when)
    env = {**os.environ, "NSE_HISTORY_DIR": os.environ.get("HISTORY_DIR", ""), "NTFY_TOPIC": "", "TELEGRAM_BOT_TOKEN": "", "WEBHOOK_URL": ""}
    if when != "now":
        env["QS_FAKE_NOW"] = when
    t = time.time()
    r = subprocess.run([sys.executable, "-m", "quantscreener", "snapshot", str(site)] + ["--backtests"] * (extra == "backtests"), cwd=ROOT, env=env, capture_output=True, text=True)
    print(f"\n## Refresh at {when}{' with ' + extra if extra else ''}: exit {r.returncode}, {time.time() - t:.0f} s\n\n```\n{r.stdout.strip()[-1500:]}\n```")
    bad = [x for x in r.stderr.splitlines() if re.search(r"warning|error|traceback|exception|failed", x, re.I)]
    print(f"\n{len(bad)} log lines with a warning or an error" + (":\n```\n" + "\n".join(cut(x, 260) for x in bad[:25]) + "\n```" if bad else "."))
    if r.returncode:
        print("```\n" + r.stderr[-3000:] + "\n```")
    print("\nWhat the deploy job would say about it:\n```\n" + "\n".join(site_summary(site)) + "\n```")
    return site


def describe(site: Path):
    global seen_alert
    for m in ("IN", "US"):
        st, scr, f, sig = (load(site, f"{x}-{m}") or {} for x in ("status", "screener", "followup", "signals"))
        rows, rk = scr.get("rows") or [], scr.get("ranking") or {}
        labels = {}
        for r in rows:
            labels[r["signal"]] = labels.get(r["signal"], 0) + 1
        print(f"\n### {m}: {st.get('status')}, cycle {num(st.get('cycle_seconds'))} s, last error {cut(st.get('last_error'))}")
        print(f"* screener: {len(rows)} rows, ranked on {rk.get('as_of')} from {rk.get('source')}: {labels}")
        print(f"* follow-up: record {f.get('record')}, before the ranking {f.get('old_record')}")
        for x in f.get("signals") or []:
            print(f"  * {x['symbol']} ({x['signal']}, {x['entry_date']}, {'ranked' if x.get('ranked') else 'old rule'}) {num(x['entry'], 2)} -> {num(x.get('price') if x['status'] == 'open' else x.get('exit'), 2)}: "
                  f"{num(x.get('return_pct'))}% = market {num(x.get('market_pct'))} + industry {num(x.get('group_pct'))} + own {num(x.get('own_pct'))}; **{x['action']}** {cut(x['text'])} [{len(x.get('events') or [])} events]")
        print(f"* paper trades: {cut(json.dumps(sig.get('summary')), 500)}")
    p, b, c = load(site, "picks-IN") or {}, load(site, "portfolio-IN") or {}, load(site, "costs") or {}
    last = p.get("latest") or {}
    print(f"\n### Daily picks, latest list {last.get('date')} written {last.get('made_at')}: " + (", ".join(f"{x['symbol']} {num(x.get('score'), 0)}{' (since ' + x['since'] + ')' if x.get('since') else ''}" for x in last.get("picks") or []) or "none"))
    print(f"* left out: {cut('; '.join(x['symbol'] + ': ' + str(x['why']) for x in last.get('left_out') or []), 900)}")
    print(f"* record: {cut(json.dumps(p.get('stats')), 700)}\n* before the ranking: {cut(json.dumps(p.get('old_stats')), 500)}")
    o = b.get("orders") or {}
    print(f"\n### Model portfolio: {len(b.get('holdings') or [])} holdings, stats {cut(json.dumps(b.get('stats')), 400)}")
    print(f"* orders for {o.get('for')}, written {o.get('made_at')}: buy {', '.join(x['symbol'] for x in o.get('buy') or [])}; sell {', '.join(x['symbol'] for x in o.get('sell') or [])}; still to fill {len(o.get('pending') or [])}")
    print(f"* costs: {cut(json.dumps({k: v for k, v in c.items() if not isinstance(v, (list, dict))}), 400)}")
    alerts = load(site, "alerts") or []
    new = [a for a in alerts if a["id"] > seen_alert] if seen_alert else alerts[:6]
    print(f"\n### {'New alerts' if seen_alert else 'Latest alerts so far'}: {len(new)}")
    for a in new[:20]:
        print(f"* {a['created'][:16]} {a['kind']}: **{a['title']}** {cut(a['body'], 420)}")
    seen_alert = max([seen_alert, *(a["id"] for a in alerts)])


def pack(site: Path) -> str:
    """The page's data files, with as many of the stock pages as there is room for."""
    files = sorted((site / "api").glob("*.json"), key=lambda p: (p.name.startswith("stock_"), p.name))
    keep, blob = [p for p in files if not p.name.startswith("stock_")], ""
    stocks = [p for p in files if p.name.startswith("stock_")]
    for n in (len(stocks), 25, 12, 5, 0):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:xz") as t:
            for p in keep + stocks[:n]:
                t.add(p, arcname=p.name)
        blob = base64.b64encode(buf.getvalue()).decode()
        if len(blob) <= BLOB:
            break
    return blob


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    print("# Dress rehearsal on the hosted app's saved state")
    db = Path(os.environ.get("DB_PATH", "run/quantscreener.db"))
    print(f"\ndatabase: {db.stat().st_size / 1e6:.1f} MB" if db.exists() else "\nno saved database was found: this starts from nothing")
    last = None
    for moment in sys.argv[1:] or ["now"]:
        last = refresh(re.sub(r"T(\d\d)(\d\d)$", r"T\1:\2", moment))  # RUN.txt can't hold a colon
        describe(last)
        sys.stdout.flush()
    if last is not None and (last / "api").exists():
        print(f"\n## The page's data files after the last refresh\n\n```\n<<<SITE {pack(last)} SITE>>>\n```")
