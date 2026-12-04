"""Nifty option chain from Upstox, for servers that NSE's website blocks.

NSE refuses most cloud and datacenter IP addresses, so on a VPS the free NSE
option chain usually fails. Upstox's read-only *Analytics Token* fixes that:
it is free with an Upstox account, valid for one year, needs no daily login,
and covers the option chain (with Greeks), option contracts, quotes and
candles. Create it at account.upstox.com/developer/apps (Analytics tab) and
set UPSTOX_ANALYTICS_TOKEN. Field names follow Upstox's published API (the
same schema its official SDK is generated from):

GET /v2/option/contract?instrument_key=NSE_INDEX|Nifty 50          -> expiries
GET /v2/option/chain?instrument_key=...&expiry_date=YYYY-MM-DD     -> chain
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime

import httpx
import numpy as np

from .base import IST, now_ist

log = logging.getLogger(__name__)

BASE = "https://api.upstox.com"
INDEX_KEYS = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank"}


def _f(v) -> float:
    try:
        x = float(v)
        return x if np.isfinite(x) else 0.0
    except (TypeError, ValueError):
        return 0.0


class UpstoxClient:
    name = "upstox"

    def __init__(self, token: str, client: httpx.Client | None = None):
        self._headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        self._client = client or httpx.Client(base_url=BASE, timeout=15)
        self._expiries: dict[str, tuple[float, list[date]]] = {}
        self.last_error: str | None = None

    def _get(self, path: str, params: dict) -> list | None:
        try:
            r = self._client.get(path, params=params, headers=self._headers)
        except httpx.HTTPError as e:
            self.last_error = f"network: {e}"
            log.info("Upstox %s failed: %s", path, e)
            return None
        if r.status_code != 200:
            # 401: token expired or revoked (an Analytics Token lasts a year; a new one revokes the old)
            self.last_error = f"HTTP {r.status_code}: {r.text[:200]}"
            log.warning("Upstox %s -> %s", path, self.last_error)
            return None
        try:
            body = r.json()
        except ValueError:
            self.last_error = "invalid JSON"
            return None
        if body.get("status") != "success":
            self.last_error = str(body.get("errors") or body)[:200]
            return None
        self.last_error = None
        return body.get("data") or []

    def expiries(self, symbol: str = "NIFTY") -> list[date]:
        hit = self._expiries.get(symbol)
        if hit and time.time() - hit[0] < 6 * 3600:
            return hit[1]
        data = self._get("/v2/option/contract", {"instrument_key": INDEX_KEYS.get(symbol, symbol)})
        if data is None:
            return hit[1] if hit else []
        out = set()
        for c in data:
            try:
                out.add(date.fromisoformat(str(c.get("expiry"))[:10]))
            except ValueError:
                continue
        exp = sorted(out)
        self._expiries[symbol] = (time.time(), exp)
        return exp

    def option_chain(self, symbol: str = "NIFTY", expiry: date | None = None) -> dict | None:
        """Nearest-expiry chain in the same shape as the NSE client's."""
        today = now_ist().date()
        if expiry is None:
            upcoming = [d for d in self.expiries(symbol) if d >= today]
            if not upcoming:
                return None
            expiry = upcoming[0]
        data = self._get("/v2/option/chain", {"instrument_key": INDEX_KEYS.get(symbol, symbol),
                                              "expiry_date": expiry.isoformat()})
        if not data:
            return None
        rows, spot = [], 0.0
        for item in data:
            strike = _f(item.get("strike_price"))
            if strike <= 0:
                continue
            spot = spot or _f(item.get("underlying_spot_price"))
            row = {"strike": strike}
            for side, key in (("ce", "call_options"), ("pe", "put_options")):
                opt = item.get(key) or {}
                md, gk = opt.get("market_data") or {}, opt.get("option_greeks") or {}
                oi = _f(md.get("oi"))
                row.update({
                    f"{side}_oi": oi, f"{side}_chg_oi": oi - _f(md.get("prev_oi")) if md.get("prev_oi") is not None else 0.0,
                    f"{side}_iv": _f(gk.get("iv")), f"{side}_ltp": _f(md.get("ltp")),
                    f"{side}_volume": _f(md.get("volume")), f"{side}_bid": _f(md.get("bid_price")),
                    f"{side}_ask": _f(md.get("ask_price")), f"{side}_delta": _f(gk.get("delta")),
                    f"{side}_theta": _f(gk.get("theta")), f"{side}_vega": _f(gk.get("vega")),
                    f"{side}_gamma": _f(gk.get("gamma")),
                })
            rows.append(row)
        if not rows or spot <= 0:
            return None
        # IV is quoted in percent like NSE's; convert if a feed ever sends decimals
        ivs = [v for r in rows for v in (r["ce_iv"], r["pe_iv"]) if v > 0]
        if ivs and float(np.median(ivs)) < 3:
            for r in rows:
                r["ce_iv"] *= 100
                r["pe_iv"] *= 100
        return {
            "symbol": symbol, "spot": spot,
            "expiry": expiry.strftime("%d-%b-%Y"),  # NSE's format, which the engine parses
            "timestamp": datetime.now(IST).isoformat(),
            "rows": sorted(rows, key=lambda r: r["strike"]),
            "source": "upstox",
        }
