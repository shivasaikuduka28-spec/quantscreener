"""The hosted app's scripts. The refresh ticker covers both markets' sessions, never spins, always hands over."""
import importlib.util
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS = Path(__file__).parent.parent / ".github/scripts"


def load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ticker = load("ticker")
UTC = timezone.utc


class Fake:
    """A GitHub that records what was started, and a clock that jumps on sleep."""

    def __init__(self, t0, busy=False):
        self.t, self.started, self.busy = t0, [], busy

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)

    def unfinished(self, wf):
        return int(self.busy)

    def start(self, wf):
        self.started.append((wf, self.t))


def run_chain(t0, until):
    """Follow a chain of tickers: each successor starts when its parent ends."""
    f, runs = Fake(t0), 0
    while f.t < until:
        n0 = sum(w == "ticker.yml" for w, _ in f.started)
        ticker.run(f, f.now, f.sleep)
        runs += 1
        assert runs < 200, "the chain is spinning"
        if sum(w == "ticker.yml" for w, _ in f.started) == n0:
            break
    return f, runs


def test_windows():
    assert ticker.in_window(datetime(2026, 12, 28, 2, 0, tzinfo=UTC))        # Monday 07:30 IST
    assert not ticker.in_window(datetime(2026, 12, 28, 1, 59, tzinfo=UTC))
    assert not ticker.in_window(datetime(2026, 12, 27, 5, 0, tzinfo=UTC))    # Sunday
    assert ticker.seconds_to_window(datetime(2026, 12, 28, 21, 30, tzinfo=UTC)) == 4.5 * 3600
    assert ticker.seconds_to_window(datetime(2027, 1, 1, 21, 30, tzinfo=UTC)) == 52.5 * 3600  # Friday night


def test_one_start_covers_the_whole_week():
    """Started once on Sunday evening, the chain refreshes every 10 minutes in
    every window until Friday's New York close, then stops by itself."""
    f, runs = run_chain(datetime(2026, 12, 27, 21, 0, tzinfo=UTC), datetime(2027, 1, 4, tzinfo=UTC))
    ticks = [t for w, t in f.started if w == "deploy.yml"]
    for day in range(28, 33):
        d = datetime(2026, 12, 28, tzinfo=UTC) + timedelta(days=day - 28)
        pre_open = [t for t in ticks if d + timedelta(hours=2, minutes=45) <= t < d + timedelta(hours=3, minutes=45)]
        assert len(pre_open) >= 5, d  # India's hour before the open, 08:15-09:15 IST
        for a, b in ticker.WINDOWS:
            inside = [t for t in ticks if d + timedelta(minutes=a) <= t < d + timedelta(minutes=b)]
            gaps = [(y - x).total_seconds() for x, y in zip(inside, inside[1:])]
            assert len(inside) >= (b - a) / 10 - 2 and max(gaps) <= 1200
    assert all(ticker.in_window(t) for t in ticks)
    assert max(ticks) < datetime(2027, 1, 1, 21, 30, tzinfo=UTC)
    assert runs < 25


def test_never_spins_when_closed():
    for t0 in (datetime(2026, 12, 25, 21, 30, tzinfo=UTC), datetime(2026, 12, 26, 12, tzinfo=UTC),
               datetime(2026, 12, 27, 18, 0, tzinfo=UTC)):  # Friday night, Saturday, Sunday 8 hours early
        f = Fake(t0)
        assert ticker.run(f, f.now, f.sleep) == 0
        assert f.started == []


def test_skips_a_tick_while_a_refresh_runs_and_survives_errors():
    f = Fake(datetime(2026, 12, 28, 5, tzinfo=UTC), busy=True)
    ticker.run(f, f.now, f.sleep)
    assert [w for w, _ in f.started] == ["ticker.yml"]

    class Broken(Fake):
        def start(self, wf):
            raise OSError("network down")
    b = Broken(datetime(2026, 12, 28, 5, tzinfo=UTC))
    assert ticker.run(b, b.now, b.sleep) > 30


def test_ensure_restarts_a_broken_chain():
    f = Fake(datetime(2026, 12, 28, 5, tzinfo=UTC))
    assert "started" in ticker.ensure(f, f.now) and [w for w, _ in f.started] == ["ticker.yml"]
    f = Fake(datetime(2026, 12, 28, 5, tzinfo=UTC), busy=True)
    assert ticker.ensure(f, f.now) == "a ticker is running" and not f.started
    f = Fake(datetime(2026, 12, 26, 5, tzinfo=UTC))
    ticker.ensure(f, f.now)
    assert not f.started


def test_backtests_rerun_once_a_day_after_the_close_or_when_the_method_changed(tmp_path):
    """They waited for one entry of GitHub's schedule: on 24 December it fired six hours late, on other days not at all."""
    due = load("backtests_due").due
    saved = lambda at, **r: [{"index": {"generated_at": at, "results": {"daily_h1": {"n_separate": 9, **r}, "intraday_h12": {"error": "not enough data"}}}}] * 2
    thu = datetime(2026, 12, 24, 10, 50, tzinfo=UTC)
    fresh = saved("2026-12-23T16:25:00+05:30")  # yesterday, 10:55 UTC
    assert due(fresh, thu) and not due(fresh, thu.replace(hour=9))  # not while the NSE is open
    assert not due(saved("2026-12-24T16:21:00+05:30"), thu.replace(hour=18))  # done today
    assert not due(fresh, datetime(2026, 12, 26, 12, tzinfo=UTC))  # Saturday
    old = [{"index": {"generated_at": "2026-12-24T16:21:00+05:30", "results": {"daily_h1": {"n_predictions": 9}}}}] * 2
    assert due(old, thu.replace(hour=4)) and due([None, fresh[0]], thu.replace(hour=4)) and due([], thu)
    assert not due(old, thu, tried="2026-12-24T09:00:00+00:00") and due(old, thu, tried="2026-12-24T07:00:00+00:00")  # it failed: not at every refresh
    # as the workflow calls it: no database, then one with results
    db = tmp_path / "q.db"
    call = lambda: subprocess.run([sys.executable, str(SCRIPTS / "backtests_due.py"), str(db)], capture_output=True, text=True, timeout=60).stdout.strip()
    assert call() == "true"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT, updated TEXT)")
    now = saved(datetime.now(UTC).isoformat())
    c.executemany("INSERT INTO kv VALUES (?,?,'')", [(f"backtests:{m}", json.dumps(now[0])) for m in ("IN", "US")])
    c.commit()
    c.close()
    assert call() == "false"
