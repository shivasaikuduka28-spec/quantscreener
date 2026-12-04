"""Plumbing that keeps free data sources usable from a server: a shared
request throttle with a cool-down after "too many requests", and an on-disk
cache so a restart (or a rate-limited hour) serves the last good data instead
of nothing.

Yahoo Finance has no published limits and throttles busy IP addresses (cloud
servers more than home connections), so every Yahoo call goes through one
RateGate and every result is kept on disk.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)


class RateGate:
    """At most `rate` requests per second on average (bursts up to `burst`),
    at most `concurrency` in flight, and after penalize() no requests at all for
    a cool-down that doubles on every repeat (30 s, 60 s, ... up to 15 min) and
    resets after a success."""

    def __init__(self, rate: float = 2.0, burst: int = 5, concurrency: int = 4,
                 base_cooldown: float = 30.0, max_cooldown: float = 900.0,
                 clock=time.monotonic, sleep=time.sleep):
        self.rate, self.burst = float(rate), float(burst)
        self.base_cooldown, self.max_cooldown = base_cooldown, max_cooldown
        self._clock, self._sleep = clock, sleep
        self._tokens = float(burst)
        self._last = clock()
        self._lock = threading.Lock()
        self._sem = threading.BoundedSemaphore(concurrency)
        self._cool_until = 0.0
        self._cooldown = base_cooldown
        self.penalties = 0

    def cooling(self) -> float:
        """Seconds of cool-down left (0 when requests are allowed)."""
        return max(0.0, self._cool_until - self._clock())

    def __enter__(self):
        self._sem.acquire()
        try:
            while True:
                with self._lock:
                    now = self._clock()
                    self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
                    self._last = now
                    if self._tokens >= 1:
                        self._tokens -= 1
                        return self
                    wait = (1 - self._tokens) / self.rate
                self._sleep(wait)
        except BaseException:
            self._sem.release()
            raise

    def __exit__(self, *exc):
        self._sem.release()
        return False

    def penalize(self, reason: str = "rate limited") -> None:
        with self._lock:
            self._cool_until = self._clock() + self._cooldown
            log.warning("upstream %s: pausing requests for %.0f s", reason, self._cooldown)
            self._cooldown = min(self._cooldown * 2, self.max_cooldown)
            self.penalties += 1

    def ok(self) -> None:
        with self._lock:
            if self._clock() >= self._cool_until:
                self._cooldown = self.base_cooldown


_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def _fname(*parts: str) -> str:
    return "__".join(_SAFE.sub(lambda m: f"%{ord(m.group()):02X}", p) for p in parts)


def _guess_unit(t: np.ndarray) -> str:
    """Files written before the unit was stored hold epoch counts in the
    index's own unit; any date after 1973 tells them apart by magnitude."""
    big = float(np.abs(t).max()) if len(t) else 0.0
    return "s" if big < 1e11 else "ms" if big < 1e14 else "us" if big < 1e17 else "ns"


class DiskCache:
    """Price frames as .npz (no pickle) and small JSON documents, one file per
    key, written atomically. Safe to delete at any time."""

    COLS = ("open", "high", "low", "close", "volume")

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _atomic(self, path: Path, write) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                write(fh)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # ---- price frames ------------------------------------------------------
    def put_frame(self, key: tuple[str, ...], df: pd.DataFrame, meta: dict) -> None:
        if df is None or df.empty or getattr(df.index, "tz", None) is None:
            return
        idx = df.index
        # pandas 3 keeps whatever resolution the source used (yfinance builds
        # second-resolution indexes), and asi8 counts in that unit: pin it to ns
        arrays = {"t": idx.tz_convert("UTC").tz_localize(None).as_unit("ns").asi8.astype(np.int64),
                  "unit": np.array("ns"), "tz": np.array(str(idx.tz)), "meta": np.array(json.dumps(meta))}
        for c in self.COLS:
            arrays[c] = df[c].to_numpy(dtype=float) if c in df else np.zeros(len(df))
        try:
            self._atomic(self.root / (_fname(*key) + ".npz"), lambda fh: np.savez(fh, **arrays))
        except OSError as e:
            log.info("cache write %s failed: %s", key, e)

    def get_frame(self, key: tuple[str, ...]) -> tuple[pd.DataFrame, dict] | None:
        path = self.root / (_fname(*key) + ".npz")
        if not path.exists():
            return None
        try:
            with np.load(path, allow_pickle=False) as z:
                t = z["t"].astype(np.int64)
                unit = str(z["unit"]) if "unit" in z.files else _guess_unit(t)
                idx = pd.DatetimeIndex(pd.to_datetime(t, unit=unit, utc=True)).tz_convert(str(z["tz"]))
                df = pd.DataFrame({c: z[c] for c in self.COLS}, index=idx)
                meta = json.loads(str(z["meta"]))
            return df, meta
        except Exception as e:  # truncated or foreign file: ignore it
            log.info("cache read %s failed: %s", path.name, e)
            return None

    # ---- JSON documents ----------------------------------------------------
    def put_json(self, key: tuple[str, ...], doc: dict) -> None:
        try:
            data = json.dumps(doc, default=str).encode()
            self._atomic(self.root / (_fname(*key) + ".json"), lambda fh: fh.write(data))
        except (OSError, TypeError, ValueError) as e:
            log.info("cache write %s failed: %s", key, e)

    def get_json(self, key: tuple[str, ...]) -> dict | None:
        path = self.root / (_fname(*key) + ".json")
        try:
            return json.loads(path.read_text()) if path.exists() else None
        except (OSError, ValueError) as e:
            log.info("cache read %s failed: %s", path.name, e)
            return None
