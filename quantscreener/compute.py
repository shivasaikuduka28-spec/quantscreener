"""One long-lived thread for all model fitting.

scikit-learn's gradient boosting runs on OpenMP, and libgomp gives every
calling thread its own worker team. As soon as a second Python thread trains
a model (a second market's refresh loop, or a web worker opening a stock page)
the process holds more OpenMP threads than CPUs, libgomp throttles its
spin-wait, and every fit gets about 4x slower for as long as both threads live.
Running every fit on this one thread keeps a single team, so refreshes stay
fast. Network and disk I/O stay on the callers' threads.

Work is queued by priority, lower first: INTERACTIVE (stock pages), REFRESH
(market refreshes; the default market's sort first) and BACKGROUND
(backtests). Long jobs call COMPUTE.service() between steps, which runs any
queued job more urgent than the current one right there, so a stock page or a
refresh waits about a second for a running backtest rather than minutes.
"""
from __future__ import annotations

import itertools
import queue
import threading
from concurrent.futures import Future

INTERACTIVE, REFRESH, BACKGROUND = 0, 1, 2


class Compute:
    def __init__(self):
        self._q: queue.PriorityQueue = queue.PriorityQueue()
        self._seq = itertools.count()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._running: list[float] = []  # priorities of the jobs on the compute thread, innermost last

    def _ensure_worker(self):
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="compute", daemon=True)
                self._thread.start()

    def in_worker(self) -> bool:
        return threading.current_thread() is self._thread

    def submit(self, fn, *args, priority: float = REFRESH, **kwargs) -> Future:
        fut: Future = Future()
        if self.in_worker():  # re-entrant: run inline, as urgent as the job that called it
            self._execute((min([priority, *self._running[-1:]]), 0, fn, args, kwargs, fut))
            return fut
        self._ensure_worker()
        self._q.put((priority, next(self._seq), fn, args, kwargs, fut))
        return fut

    def run(self, fn, *args, priority: float = REFRESH, **kwargs):
        """Run fn on the compute thread and wait for its result."""
        return self.submit(fn, *args, priority=priority, **kwargs).result()

    def service(self) -> None:
        """Called by long jobs between steps: run every queued job that is more
        urgent than the current one, then return. No-op off the compute thread."""
        if not self.in_worker() or not self._running:
            return
        limit = self._running[-1]
        while True:
            with self._q.mutex:
                if not self._q.queue or self._q.queue[0][0] >= limit:
                    return
            # only this thread takes from the queue, so the head can only have become more urgent
            self._execute(self._q.get_nowait())

    def _execute(self, item):
        prio, _, fn, args, kwargs, fut = item
        if not fut.set_running_or_notify_cancel():
            return
        self._running.append(prio)
        try:
            fut.set_result(fn(*args, **kwargs))
        except BaseException as e:  # delivered to the waiting caller
            fut.set_exception(e)
        finally:
            self._running.pop()

    def _worker(self):
        while True:
            self._execute(self._q.get())


COMPUTE = Compute()
