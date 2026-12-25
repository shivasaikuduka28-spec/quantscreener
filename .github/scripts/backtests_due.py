"""Whether this deploy should rerun the daily backtests: prints true or false.

They used to wait for one entry of GitHub's schedule, which fires hours late or
not at all. Any refresh after the NSE's close now does it, once a day; saved
results made by an earlier method are redone at once.

    python .github/scripts/backtests_due.py run/quantscreener.db
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, time, timedelta, timezone

AFTER = time(10, 40)  # UTC: 16:10 in India, once the day's bars are complete
METHOD = "n_separate"  # in every result since the daily forecasts are traded from the open


def due(saved: list[dict | None], now: datetime, tried: str | None = None) -> bool:
    """`saved`: each market's stored results; `tried`: when a rerun last began."""
    if tried and now - datetime.fromisoformat(tried) < timedelta(hours=3):
        return False  # one that failed is not repeated at every refresh
    results = [((s or {}).get("index") or {}).get("results") or {} for s in saved]
    if not saved or any(not r for r in results) or any(METHOD not in v for r in results for v in r.values() if "error" not in v):
        return True
    oldest = min(datetime.fromisoformat(s["index"]["generated_at"]) for s in saved)
    return now.weekday() < 5 and now.time() >= AFTER and now - oldest > timedelta(hours=15)


def read(path: str) -> tuple[list[dict | None], str | None]:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        got = {k: json.loads(v) for k, v in db.execute("SELECT k, v FROM kv WHERE k IN ('backtests:IN', 'backtests:US', 'backtests_tried')")}
    finally:
        db.close()
    return [got.get("backtests:IN"), got.get("backtests:US")], got.get("backtests_tried")


if __name__ == "__main__":
    try:
        results, last_try = read(sys.argv[1])
        print(str(due(results, datetime.now(timezone.utc), last_try)).lower())
    except (sqlite3.Error, ValueError, KeyError) as e:  # no database yet, or one that can't be read
        print(f"backtests: {e}", file=sys.stderr)
        print("true")
