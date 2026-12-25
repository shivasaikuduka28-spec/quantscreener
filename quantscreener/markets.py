"""Market definitions. Everything market-specific (exchange calendar, index,
volatility index, currency, costs, universe, cues, whether options analytics
apply) lives here, so the models and the engine are written once.

* IN: NSE. Nifty 50 forecasts, Nifty options desk, Nifty 50 stock screener.
* US: NYSE/Nasdaq. S&P 500 outlook as market context and a US large-cap
  equity screener. Equities only: no options analytics.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .data.base import NSE, NYSE, Calendar
from .universe import (BANKNIFTY_INDEX, GLOBAL_CUES, INDIA_VIX, NIFTY50, NIFTY_INDEX, SP500_INDEX,
                       US_CONTEXT, US_CUES, US_LARGE_CAP, US_VIX, get_universe)

INDIA_YAHOO = {NIFTY_INDEX, BANKNIFTY_INDEX, INDIA_VIX, "^BSESN", "^CNXIT", "^NSMIDCP", "^CRSLDX"}


@dataclass(frozen=True, eq=False)
class Market:
    id: str
    name: str
    exchange: str
    cal: Calendar
    index_symbol: str
    index_name: str
    vix_symbol: str
    vix_name: str
    currency: str
    currency_symbol: str
    locale: str
    tz_label: str
    has_options: bool
    yahoo_suffix: str
    cost_round_trip: float
    days_per_year: int
    universe: dict[str, str]
    universe_name: str
    cost_of_equity: float = 0.10                                # a year's required return: turns 12-month targets into today's value
    segments: dict[str, str] = field(default_factory=dict)     # symbol -> "large" / "mid" / "small" (India)
    segment_info: tuple = ()                                    # per segment: label, index, count, source
    names: dict[str, str] = field(default_factory=dict)        # symbol -> company name, where known
    context: dict[str, str] = field(default_factory=dict)      # indices shown next to the main index
    global_cues: dict[str, str] = field(default_factory=dict)  # live-only cues (rates, FX, overseas)
    feature_cues: tuple[str, ...] = ()                         # global cues used as model features
    cues_blurb: str = ""
    analyst_role: str = ""
    news_desk: str = ""
    symbol_hint: str = ""

    def ysym(self, sym: str) -> str:
        """Screener symbol -> Yahoo symbol (RELIANCE -> RELIANCE.NS; AAPL stays AAPL)."""
        if not self.yahoo_suffix or sym.startswith("^") or "=" in sym or sym.endswith(self.yahoo_suffix):
            return sym
        return sym + self.yahoo_suffix

    def base(self, sym: str) -> str:
        """Yahoo symbol -> screener symbol (RELIANCE.NS -> RELIANCE; AAPL stays AAPL)."""
        if self.yahoo_suffix and sym.endswith(self.yahoo_suffix):
            return sym[: -len(self.yahoo_suffix)]
        return sym

    def meta(self) -> dict:
        """What the dashboard needs to label and format this market."""
        return {
            "id": self.id, "name": self.name, "exchange": self.exchange, "index_symbol": self.index_symbol,
            "index_name": self.index_name, "vix_name": self.vix_name, "currency": self.currency,
            "currency_symbol": self.currency_symbol, "locale": self.locale, "tz": str(self.cal.tz),
            "tz_label": self.tz_label, "has_options": self.has_options, "universe_name": self.universe_name,
            "universe_size": len(self.universe), "bars_per_session": self.cal.bars_per_session(5),
            "cost_round_trip": self.cost_round_trip, "cues_blurb": self.cues_blurb,
            "open_time": self.cal.open.strftime("%H:%M"), "close_time": self.cal.close.strftime("%H:%M"),
            "segments": list(self.segment_info),
        }


def market_of_yahoo(sym: str) -> str:
    """Which market a Yahoo symbol trades in (used by the synthetic provider)."""
    return "IN" if sym.endswith((".NS", ".BO")) or sym in INDIA_YAHOO else "US"


def _india_universe(settings) -> dict:
    from .data import nse_indices
    spec = getattr(settings, "universe", "segments")
    if nse_indices.is_segment_spec(spec):
        r = nse_indices.resolve(spec, getattr(settings, "cache_dir", None), live=not getattr(settings, "synthetic", False))
        name = ", ".join(i["index"] for i in r["info"])
        return {"universe": r["universe"], "segments": r["segments"], "names": r["names"],
                "segment_info": tuple(r["info"]), "universe_name": name or "NSE stocks"}
    u = get_universe(spec, NIFTY50, ("nifty50",))
    return {"universe": u, "universe_name": "Nifty 50 stocks" if spec.strip().lower() == "nifty50" else "NSE stocks"}


def _india(settings) -> Market:
    uni = _india_universe(settings)
    return Market(
        id="IN", name="India", exchange="NSE", cal=NSE, index_symbol=NIFTY_INDEX, index_name="Nifty 50",
        vix_symbol=INDIA_VIX, vix_name="India VIX", currency="INR", currency_symbol="₹", locale="en-IN",
        tz_label="IST", has_options=True, yahoo_suffix=".NS",
        cost_round_trip=0.0025,  # brokerage + STT + stamp duty + slippage on delivery trades
        days_per_year=250,
        cost_of_equity=0.12,
        **uni,
        context={"Bank Nifty": BANKNIFTY_INDEX},
        global_cues=dict(GLOBAL_CUES),
        feature_cues=("S&P 500", "Nasdaq", "Nikkei", "USD/INR", "Brent", "US 10Y"),
        cues_blurb="Indian indices, India VIX and the global markets that lead the open.",
        analyst_role="a top-ranked Indian equity research analyst covering NSE-listed companies",
        news_desk="Indian markets (Nifty, Bank Nifty, NSE stocks)",
        symbol_hint="NSE symbols such as RELIANCE, HDFCBANK, TCS",
    )


def _us(settings) -> Market:
    return Market(
        id="US", name="United States", exchange="NYSE / Nasdaq", cal=NYSE, index_symbol=SP500_INDEX,
        index_name="S&P 500", vix_symbol=US_VIX, vix_name="VIX", currency="USD", currency_symbol="$",
        locale="en-US", tz_label="ET", has_options=False, yahoo_suffix="",
        cost_round_trip=0.0010,  # commission-free brokers: spread + slippage + SEC/TAF fees
        days_per_year=252,
        cost_of_equity=0.09,
        universe=get_universe(getattr(settings, "us_universe", "us_large_cap"), US_LARGE_CAP,
                              ("us_large_cap", "us", "sp100")),
        universe_name="US large caps",
        context=dict(US_CONTEXT),
        global_cues=dict(US_CUES),
        feature_cues=("US 10Y", "Dollar Index", "WTI crude", "DAX", "Nikkei"),
        cues_blurb="US indices, VIX, index futures, rates, the dollar, commodities and overseas markets.",
        analyst_role="a top-ranked US equity research analyst covering S&P 500 companies",
        news_desk="US markets (S&P 500, Nasdaq, Dow, US large-cap stocks)",
        symbol_hint="US tickers such as AAPL, MSFT, NVDA, BRK-B",
    )


BUILDERS = {"IN": _india, "US": _us}


def get_markets(settings, ids: str | list[str] | None = None) -> dict[str, Market]:
    """Markets enabled by the MARKETS setting (default "IN,US"), in that order."""
    if ids is None:
        ids = getattr(settings, "markets", "IN,US")
    if isinstance(ids, str):
        ids = [x.strip().upper() for x in ids.split(",") if x.strip()]
    out = {i: BUILDERS[i](settings) for i in ids if i in BUILDERS}
    return out or {"IN": _india(settings)}
