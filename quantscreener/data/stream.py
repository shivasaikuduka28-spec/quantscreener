"""Real-time prices from Yahoo Finance's streaming endpoint: the websocket the
Yahoo Finance website itself uses, decoded with yfinance's own protobuf schema.
One connection carries every watched symbol, so live quotes cost no REST
requests at all (REST is what Yahoo rate-limits). If the stream is down or
blocked, quotes fall back to polling."""
from __future__ import annotations

import json
import logging
import threading
import time

log = logging.getLogger(__name__)

URL = "wss://streamer.finance.yahoo.com/?version=2"


def _decoder():
    """base64 protobuf -> dict, using the schema yfinance ships."""
    import base64

    from google.protobuf.json_format import MessageToDict
    from yfinance.pricing_pb2 import PricingData

    def decode(b64: str) -> dict:
        msg = PricingData()
        msg.ParseFromString(base64.b64decode(b64))
        return MessageToDict(msg, preserving_proto_field_name=True)
    return decode


def _connect(url: str):
    from websockets.sync.client import connect
    return connect(url, open_timeout=15, close_timeout=5)


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class YahooStream:
    """Call watch() with symbols; last() returns the newest streamed tick for a
    symbol if it is recent. The worker thread starts on the first watch() and
    reconnects with exponential backoff; after repeated failures (for example
    a network that blocks websockets) it rests for 30 minutes before trying again."""

    def __init__(self, url: str = URL, connect=_connect, decode=None, max_age: float = 180.0):
        self.url, self._connect, self._decode = url, connect, decode
        self.max_age = max_age
        self._ticks: dict[str, dict] = {}
        self._wanted: set[str] = set()
        self._sent: set[str] = set()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._ws = None
        self._stop = threading.Event()
        self.connected = False
        self.messages = 0

    # ---- public --------------------------------------------------------------
    def watch(self, symbols) -> None:
        if isinstance(symbols, str):
            symbols = [symbols]
        with self._lock:
            new = set(symbols) - self._wanted
            self._wanted |= new
            ws = self._ws if self.connected else None
        if new and ws is not None:
            self._subscribe(ws)
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="yahoo-stream", daemon=True)
            self._thread.start()

    def last(self, symbol: str, max_age: float | None = None) -> dict | None:
        t = self._ticks.get(symbol)
        if t and time.time() - t["received"] <= (self.max_age if max_age is None else max_age):
            return t
        return None

    def close(self) -> None:
        self._stop.set()
        ws, self._ws = self._ws, None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

    def status(self) -> dict:
        return {"connected": self.connected, "symbols": len(self._wanted), "messages": self.messages}

    # ---- internals -----------------------------------------------------------
    def handle(self, msg: dict) -> None:
        sym, price = msg.get("id"), _num(msg.get("price"))
        if not sym or not price:
            return
        ms = _num(msg.get("time"))
        prev = _num(msg.get("previous_close"))
        change = _num(msg.get("change"))
        if not prev and change is not None:
            prev = price - change
        self._ticks[sym] = {
            "price": price, "prev_close": prev or None, "change_pct": _num(msg.get("change_percent")),
            "day_high": _num(msg.get("day_high")), "day_low": _num(msg.get("day_low")),
            "ts": ms / 1000 if ms else time.time(), "received": time.time(),
        }
        self.messages += 1

    def _subscribe(self, ws) -> None:
        with self._lock:
            syms = sorted(self._wanted)
        try:
            ws.send(json.dumps({"subscribe": syms}))
            self._sent = set(syms)
        except Exception as e:
            log.info("stream subscribe failed: %s", e)

    def _run(self) -> None:
        decode = self._decode
        failures, backoff = 0, 5.0
        while not self._stop.is_set():
            connected_at = None
            try:
                if decode is None:
                    decode = _decoder()
                ws = self._connect(self.url)
                self._ws, self.connected, connected_at = ws, True, time.time()
                log.info("Yahoo stream connected")
                self._subscribe(ws)
                while not self._stop.is_set():
                    try:
                        raw = ws.recv(timeout=90)
                    except TimeoutError:
                        continue  # quiet market; the library keeps the connection alive with pings
                    payload = json.loads(raw).get("message") if isinstance(raw, (str, bytes)) else None
                    if payload:
                        try:
                            self.handle(decode(payload))
                        except Exception as e:
                            log.debug("stream decode failed: %s", e)
            except ImportError as e:
                log.warning("Yahoo stream disabled: %s", e)
                return
            except Exception as e:
                failures += 1
                log.info("Yahoo stream error (%d): %s", failures, e)
            finally:
                self.connected = False
                if connected_at and time.time() - connected_at > 120:
                    failures, backoff = 0, 5.0  # it was a working connection, not a flapping one
                ws, self._ws = self._ws, None
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
            if self._stop.is_set():
                return
            if failures >= 5:
                log.warning("Yahoo stream unreachable; quotes are polled. Retrying in 30 min.")
                failures, backoff = 0, 5.0
                self._stop.wait(1800)
            else:
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 300)
