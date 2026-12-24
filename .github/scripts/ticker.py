"""CI helper: keeps the hosted dashboard fresh.

`python ticker.py run` stays awake for up to 5h40m, starts the deploy workflow
every 10 minutes while a market (or its pre-open hour) is open, waits through
the overnight gap between New York's close and India's pre-open, and queues its
own successor when it starts, so a ticker is always running or waiting.

GitHub's own schedules can't be relied on for this: in December 2026 they
arrived four to six hours late, so India's pre-open and morning had refreshes on
one trading day out of nine. The schedule now only has to restart the chain
after a weekend, and `python ticker.py ensure` (run by every deploy) restarts it
if it ever breaks on a trading day.

Standard library only: this runs on a bare runner.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
# Monday to Friday, UTC: NSE 07:30-16:30 IST (the pre-open brief and picks
# included) and NYSE 08:30-16:30 New York time, in winter or summer.
WINDOWS = ((2 * 60, 11 * 60), (12 * 60 + 30, 21 * 60 + 30))
EVERY = 600             # seconds between refreshes
LIFETIME = 20400        # 5h40m; GitHub ends a job after 6 hours
MAX_WAIT = 5.5 * 3600   # wait through gaps up to this long (overnight is 4h30), stop for longer ones (weekends)


def in_window(t: datetime) -> bool:
    m = t.hour * 60 + t.minute
    return t.weekday() < 5 and any(a <= m < b for a, b in WINDOWS)


def seconds_to_window(t: datetime) -> float:
    """Seconds until a refresh window is open (0 inside one)."""
    if in_window(t):
        return 0.0
    for day in range(8):
        d = (t + timedelta(days=day)).replace(hour=0, minute=0, second=0, microsecond=0)
        if d.weekday() >= 5:
            continue
        for a, _ in WINDOWS:
            start = d + timedelta(minutes=a)
            if start > t:
                return (start - t).total_seconds()
    raise AssertionError("every week has a window")


def worth_running(t: datetime) -> bool:
    return seconds_to_window(t) <= MAX_WAIT


def needs_successor(start: datetime) -> bool:
    """Whether another ticker has work to do when this one's time is up. Never
    true for a ticker that would stop at once, so a chain can't spin over a
    weekend."""
    return worth_running(start) and worth_running(start + timedelta(seconds=LIFETIME))


class GitHub:
    def __init__(self):
        self.repo, self.ref = os.environ["REPO"], os.environ.get("REF") or "main"
        self.token = os.environ["GH_TOKEN"]

    def _call(self, method: str, path: str, body: dict | None = None):
        req = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/actions/workflows/{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"})
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else None

    def unfinished(self, workflow: str) -> int:
        """Runs of a workflow that are queued, waiting or in progress."""
        runs = (self._call("GET", f"{workflow}/runs?per_page=10") or {}).get("workflow_runs", [])
        return sum(r.get("status") != "completed" for r in runs)

    def start(self, workflow: str):
        self._call("POST", f"{workflow}/dispatches", {"ref": self.ref})


def say(msg: str):
    print(f"{datetime.now(UTC):%a %H:%M} UTC  {msg}", flush=True)


def tick(gh) -> str:
    try:
        if gh.unfinished("deploy.yml"):
            return "a refresh is still running; skipping this tick"
        gh.start("deploy.yml")
        return "refresh started"
    except Exception as e:  # a failed call must not end the ticker
        return f"could not start a refresh: {type(e).__name__}: {e}"


def run(gh, now=lambda: datetime.now(UTC), sleep=time.sleep) -> int:
    """Returns the number of refreshes asked for (used by the tests)."""
    start, ticks = now(), 0
    if not worth_running(start):
        say(f"markets are closed for another {seconds_to_window(start) / 3600:.0f} hours; stopping")
        return 0
    if needs_successor(start):
        try:
            gh.start("ticker.yml")  # waits in the "ticker" concurrency group until this run ends
            say("queued the next ticker")
        except Exception as e:
            say(f"could not queue the next ticker: {type(e).__name__}: {e}")
    while True:
        t = now()
        left = LIFETIME - (t - start).total_seconds()
        if left <= 0:
            break
        wait = seconds_to_window(t)
        if wait == 0:
            say(tick(gh))
            ticks += 1
            pause = EVERY - (now() - t).total_seconds()
        elif wait > MAX_WAIT:
            say("markets closed; stopping")
            break
        else:
            pause = min(wait, 1800)
        sleep(max(1.0, min(pause, left)))
    return ticks


def ensure(gh, now=lambda: datetime.now(UTC)) -> str:
    """Start a ticker if none is running or waiting and one would have work."""
    if not worth_running(now()):
        return "markets closed; no ticker needed"
    if gh.unfinished("ticker.yml"):
        return "a ticker is running"
    gh.start("ticker.yml")
    return "no ticker was running; started one"


if __name__ == "__main__":
    if sys.argv[1:] == ["ensure"]:
        say(ensure(GitHub()))
    else:
        run(GitHub())
