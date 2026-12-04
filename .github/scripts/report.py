"""CI helper: turn the live-check outputs in a folder into one Markdown report."""
from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

out = Path(sys.argv[1] if len(sys.argv) > 1 else "out")


def read(name: str) -> str:
    p = out / name
    return p.read_text(errors="replace") if p.exists() else ""


def block(text: str, limit: int = 9000) -> str:
    text = text.strip() or "(no output)"
    if len(text) > limit:
        text = "...\n" + text[-limit:]
    return f"```\n{text}\n```"


def json_objects(text: str) -> list:
    dec, i, objs = json.JSONDecoder(), 0, []
    while True:
        m = re.compile(r"\S").search(text, i)
        if not m:
            return objs
        try:
            obj, i = dec.raw_decode(text, m.start())
        except ValueError:
            return objs
        objs.append(obj)


def backtests(text: str) -> str:
    objs = json_objects(text)
    if not objs:
        return block(text[-3000:])
    lines = ["| Market | Model | 90% coverage | 90% width | Interval score | Brier skill | Hit rate | Forecasts |",
             "|---|---|---|---|---|---|---|---|"]
    other = []
    for o in objs:
        mid = o.get("market")
        for k, r in ((o.get("index") or {}).get("results") or {}).items():
            def f(key, fmt):
                v = r.get(key)
                return "-" if v is None else format(v, fmt)
            lines.append(f"| {mid} | {k} | {f('band90_coverage', '.3f')} | {f('band90_width_pct', '.2f')}% | "
                         f"{f('interval_score_90_pct', '.3f')}% | {f('brier_skill', '+.4f')} | "
                         f"{f('direction_hit_rate', '.3f')} | {r.get('n_predictions', '-')} |")
        sc = {k: v for k, v in (o.get("screener") or {}).items() if not isinstance(v, (list, dict))}
        other.append(f"**{mid} screener backtest:** " + ", ".join(f"{k}={v}" for k, v in sc.items()))
    return "\n".join(lines) + "\n\n" + "\n\n".join(other)


def log_lines() -> str:
    seen, keep = set(), []
    for p in sorted(out.glob("*.log")):
        for line in p.read_text(errors="replace").splitlines():
            if not re.search(r"\b(WARNING|ERROR|CRITICAL)\b|Traceback|Error:", line):
                continue
            msg = re.sub(r"^\S+ \S+ ", "", line)  # drop the timestamp so repeats collapse
            key = re.sub(r"\d+", "#", msg)[:160]
            if key in seen:
                continue
            seen.add(key)
            keep.append(f"[{p.stem}] {msg[:300]}")
    return block("\n".join(keep[:80]), 12000) if keep else "None."


now = datetime.now(timezone.utc)
parts = [
    "# Live data report",
    f"Run at {now:%Y-%m-%d %H:%M} UTC ({now + timedelta(hours=5, minutes=30):%H:%M} IST) on a GitHub-hosted runner "
    "in a US data centre. NSE's website normally refuses data-centre addresses, so NSE rows are expected to fail here.",
    "## Data sources (`python -m quantscreener check`)", block(read("check.txt")),
    "## Forecast validation on live index history (`validate --live`)", block(read("validate.txt")),
    "## One refresh cycle (`once`)", block(read("once.txt")),
    "## Backtests (`backtest`)", backtests(read("backtest.json")),
    "## Dashboard API on live data", block(read("api.txt")),
    "## Warnings and errors in the logs", log_lines(),
]
print("\n\n".join(parts))
