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
    lines = ["| Market | Model | 90% coverage | 90% width | Interval score | Brier skill | vs coin flip | Up-rate | Hit rate | From the open | The gap | Traded from the open | A trade | t | Forecasts |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    other = []
    for o in objs:
        mid = o.get("market")
        for k, r in ((o.get("index") or {}).get("results") or {}).items():
            def f(key, fmt):
                v = r.get(key)
                return "-" if v is None else format(v, fmt)
            lines.append(f"| {mid} | {k} | {f('band90_coverage', '.3f')} | {f('band90_width_pct', '.2f')}% | "
                         f"{f('interval_score_90_pct', '.3f')}% | {f('brier_skill', '+.4f')} | "
                         f"{f('brier_skill_vs_coin', '+.4f')} | {f('up_rate', '.3f')} | "
                         f"{f('direction_hit_rate', '.3f')} | {f('hit_rate_from_open', '.3f')} | {f('hit_rate_gap', '.3f')} | "
                         f"{f('strategy_total_return', '+.1%')} | {f('avg_trade_pct', '+.3f')} | {f('t_trade', '+.1f')} | {r.get('n_predictions', '-')} |")
        scr = o.get("screener") or {}
        sc = {k: v for k, v in scr.items() if not isinstance(v, (list, dict))}
        other.append(f"**{mid} screener backtest:** " + ", ".join(f"{k}={v}" for k, v in sc.items()))
        fs = scr.get("factor_sleeves") or {}
        if fs.get("rules"):
            other.append(f"**{mid} factor rules** (top {fs['names']} names, held {fs['holding_days']} sessions, "
                         f"{fs['periods']} periods from {fs['start']}):\n\n| Rule | CAGR | Sharpe | Max drawdown | Beat universe | Turnover |\n|---|---|---|---|---|---|\n"
                         + "\n".join(f"| {k} | {100 * v['cagr']:.1f}% | {v['sharpe']:.2f} | {100 * v['max_drawdown']:.1f}% | "
                                      f"{'-' if v.get('win_rate_vs_benchmark') is None else format(v['win_rate_vs_benchmark'], '.2f')} | "
                                      f"{'-' if v.get('turnover') is None else format(v['turnover'], '.2f')} |"
                                      for k, v in fs["rules"].items()))
    return "\n".join(lines) + "\n\n" + "\n\n".join(other)


TS = re.compile(r"^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[,.]\d+)? ?")


def log_lines() -> str:
    seen, keep = set(), []
    for p in sorted(out.glob("*.log")):
        for line in p.read_text(errors="replace").splitlines():
            if not re.search(r"\b(WARNING|ERROR|CRITICAL)\b|Traceback|Error:", line):
                continue
            msg = TS.sub("", line)  # drop the timestamp so repeats collapse
            key = re.sub(r"\d+", "#", msg)[:160]
            if key in seen:
                continue
            seen.add(key)
            keep.append(f"[{p.stem}] {msg[:300]}")
    return block("\n".join(keep[:80]), 12000) if keep else "None."


def tracebacks() -> str:
    """Every distinct traceback in the logs, whole: the last frame and the
    exception are what a fix needs."""
    seen, keep = set(), []
    for p in sorted(out.glob("*.log")):
        lines = p.read_text(errors="replace").splitlines()
        i = 0
        while i < len(lines):
            if lines[i].startswith("Traceback"):
                j = i + 1
                while j < len(lines) and (lines[j].startswith((" ", "\t")) or not lines[j].strip()):
                    j += 1
                tb = lines[max(0, i - 1): j + 1]  # the log line that announced it, the frames, the exception
                key = re.sub(r"\d+", "#", "\n".join(tb[-3:]))
                if key not in seen:
                    seen.add(key)
                    keep.append(f"[{p.stem}]\n" + "\n".join(tb[-60:]))
                i = j + 1
            else:
                i += 1
    return block("\n\n".join(keep[:6]), 15000) if keep else "None."


def tails(n: int = 40) -> str:
    parts = []
    for p in sorted(out.glob("*.log")):
        lines = p.read_text(errors="replace").splitlines()
        if lines:
            parts.append(f"**{p.name}** (last {min(n, len(lines))} of {len(lines)} lines)\n" + block("\n".join(lines[-n:]), 6000))
    return "\n\n".join(parts) or "No logs."


now = datetime.now(timezone.utc)
parts = [
    "# Live data report",
    f"Run at {now:%Y-%m-%d %H:%M} UTC ({now + timedelta(hours=5, minutes=30):%H:%M} IST) on a GitHub-hosted runner "
    "in a US data centre. NSE's website may refuse data-centre addresses: its rows would then fail here.",
    "## Data sources (`python -m quantscreener check`)", block(read("check.txt")),
    "## Forecast validation on live index history (`validate --live`)", block(read("validate.txt")),
    "## One refresh cycle (`once`)", block(read("once.txt"), 24000),
    "## Backtests (`backtest`)", backtests(read("backtest.json")),
    "## Options desk on real NSE closing prices (`options-backtest`)", block(read("options.txt"), 12000),
    "## Dashboard API on live data", block(read("api.txt")),
    "## Warnings and errors in the logs", log_lines(),
    "## Tracebacks", tracebacks(),
    "## Log tails", tails(),
]
print("\n\n".join(parts))
