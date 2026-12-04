"""Symbol universes and cue lists for each market.

Index constituents change over time; override the screener universe with the
UNIVERSE (India, NSE symbols) or US_UNIVERSE (US tickers) setting, as a comma
separated list, if these lists drift.
"""
from __future__ import annotations

# ---------------------------------------------------------------- India (NSE)
NIFTY_INDEX = "^NSEI"
BANKNIFTY_INDEX = "^NSEBANK"
INDIA_VIX = "^INDIAVIX"

# Global cues that lead the Indian open (shown live; some are model features).
GLOBAL_CUES = {
    "S&P 500": "^GSPC",
    "Nasdaq": "^IXIC",
    "Nikkei": "^N225",
    "Hang Seng": "^HSI",
    "US 10Y": "^TNX",
    "Dollar Index": "DX-Y.NYB",
    "USD/INR": "INR=X",
    "Brent": "BZ=F",
    "Gold": "GC=F",
}

NIFTY50: dict[str, str] = {
    "ADANIENT": "Metals & Mining", "ADANIPORTS": "Services", "APOLLOHOSP": "Healthcare",
    "ASIANPAINT": "Consumer Durables", "AXISBANK": "Financials", "BAJAJ-AUTO": "Automobile",
    "BAJFINANCE": "Financials", "BAJAJFINSV": "Financials", "BEL": "Capital Goods",
    "BHARTIARTL": "Telecom", "CIPLA": "Healthcare", "COALINDIA": "Oil Gas & Energy",
    "DRREDDY": "Healthcare", "EICHERMOT": "Automobile", "ETERNAL": "Consumer Services",
    "GRASIM": "Construction Materials", "HCLTECH": "IT", "HDFCBANK": "Financials",
    "HDFCLIFE": "Financials", "HINDALCO": "Metals & Mining", "HINDUNILVR": "FMCG",
    "ICICIBANK": "Financials", "INDIGO": "Services", "INFY": "IT", "ITC": "FMCG",
    "JIOFIN": "Financials", "JSWSTEEL": "Metals & Mining", "KOTAKBANK": "Financials",
    "LT": "Construction", "M&M": "Automobile", "MARUTI": "Automobile",
    "MAXHEALTH": "Healthcare", "NESTLEIND": "FMCG", "NTPC": "Power", "ONGC": "Oil Gas & Energy",
    "POWERGRID": "Power", "RELIANCE": "Oil Gas & Energy", "SBILIFE": "Financials",
    "SBIN": "Financials", "SHRIRAMFIN": "Financials", "SUNPHARMA": "Healthcare",
    "TATACONSUM": "FMCG", "TMPV": "Automobile", "TATASTEEL": "Metals & Mining",
    "TCS": "IT", "TECHM": "IT", "TITAN": "Consumer Durables", "TRENT": "Consumer Services",
    "ULTRACEMCO": "Construction Materials", "WIPRO": "IT",
}

# ---------------------------------------------------------------- United States
SP500_INDEX = "^GSPC"
US_VIX = "^VIX"

# Indices shown alongside the S&P 500.
US_CONTEXT = {"Nasdaq Composite": "^IXIC", "Dow Jones": "^DJI", "Russell 2000": "^RUT"}

# Rates, dollar, commodities, futures and overseas markets (shown live; the
# ones in markets.US.feature_cues are model features).
US_CUES = {
    "S&P 500 futures": "ES=F",
    "Nasdaq 100 futures": "NQ=F",
    "US 10Y": "^TNX",
    "Dollar Index": "DX-Y.NYB",
    "WTI crude": "CL=F",
    "Gold": "GC=F",
    "Bitcoin": "BTC-USD",
    "DAX": "^GDAXI",
    "FTSE 100": "^FTSE",
    "Nikkei": "^N225",
    "Hang Seng": "^HSI",
}

# Local time at which each cue's daily bar closes, in the time zone Yahoo lists
# it in. A cue's move may only be used once it is known: model features use a
# cue session only if it closed before the forecast market's next open
# (features.daily_features). FX and crypto bars span the whole calendar day.
CUE_CLOSE = {
    "^GSPC": "16:00", "^IXIC": "16:00", "^DJI": "16:00", "^RUT": "16:00",  # New York
    "^TNX": "15:00",                                                      # Cboe, Chicago time
    "DX-Y.NYB": "17:00", "ES=F": "17:00", "NQ=F": "17:00", "CL=F": "17:00", "GC=F": "17:00", "BZ=F": "17:00",
    "^N225": "15:30", "^HSI": "16:10", "^GDAXI": "17:30", "^FTSE": "16:30",
    "INR=X": "23:59", "BTC-USD": "23:59",
}

# 86 US large caps covering all 11 GICS sectors (Yahoo tickers; BRK-B uses a dash).
US_LARGE_CAP: dict[str, str] = {
    # Information Technology
    "AAPL": "Information Technology", "MSFT": "Information Technology", "NVDA": "Information Technology",
    "AVGO": "Information Technology", "ORCL": "Information Technology", "CRM": "Information Technology",
    "ADBE": "Information Technology", "AMD": "Information Technology", "CSCO": "Information Technology",
    "ACN": "Information Technology", "IBM": "Information Technology", "QCOM": "Information Technology",
    "TXN": "Information Technology", "INTU": "Information Technology", "NOW": "Information Technology",
    "AMAT": "Information Technology", "MU": "Information Technology", "INTC": "Information Technology",
    # Communication Services
    "GOOGL": "Communication Services", "META": "Communication Services", "NFLX": "Communication Services",
    "DIS": "Communication Services", "CMCSA": "Communication Services", "T": "Communication Services",
    "VZ": "Communication Services", "TMUS": "Communication Services",
    # Consumer Discretionary
    "AMZN": "Consumer Discretionary", "TSLA": "Consumer Discretionary", "HD": "Consumer Discretionary",
    "MCD": "Consumer Discretionary", "NKE": "Consumer Discretionary", "SBUX": "Consumer Discretionary",
    "LOW": "Consumer Discretionary", "BKNG": "Consumer Discretionary", "TJX": "Consumer Discretionary",
    # Consumer Staples
    "WMT": "Consumer Staples", "PG": "Consumer Staples", "KO": "Consumer Staples", "PEP": "Consumer Staples",
    "COST": "Consumer Staples", "PM": "Consumer Staples", "MO": "Consumer Staples", "MDLZ": "Consumer Staples",
    # Financials
    "BRK-B": "Financials", "JPM": "Financials", "V": "Financials", "MA": "Financials", "BAC": "Financials",
    "WFC": "Financials", "GS": "Financials", "MS": "Financials", "AXP": "Financials", "BLK": "Financials",
    "C": "Financials", "SCHW": "Financials", "SPGI": "Financials",
    # Health Care
    "LLY": "Health Care", "UNH": "Health Care", "JNJ": "Health Care", "ABBV": "Health Care",
    "MRK": "Health Care", "PFE": "Health Care", "TMO": "Health Care", "ABT": "Health Care",
    "DHR": "Health Care", "AMGN": "Health Care", "ISRG": "Health Care", "GILD": "Health Care",
    # Industrials
    "CAT": "Industrials", "GE": "Industrials", "HON": "Industrials", "UNP": "Industrials",
    "UPS": "Industrials", "RTX": "Industrials", "BA": "Industrials", "DE": "Industrials", "LMT": "Industrials",
    # Energy, Utilities, Real Estate, Materials
    "XOM": "Energy", "CVX": "Energy", "COP": "Energy",
    "NEE": "Utilities", "DUK": "Utilities", "SO": "Utilities",
    "PLD": "Real Estate", "AMT": "Real Estate",
    "LIN": "Materials",
}


def yahoo_symbol(nse_symbol: str) -> str:
    """NSE symbol -> Yahoo symbol (RELIANCE -> RELIANCE.NS). Kept for callers
    that only deal with India; markets.Market.ysym is the general version."""
    if nse_symbol.startswith("^") or "=" in nse_symbol or nse_symbol.endswith(".NS"):
        return nse_symbol
    return f"{nse_symbol}.NS"


def get_universe(spec: str, builtin: dict[str, str] | None = None, builtin_names=("nifty50",)) -> dict[str, str]:
    """A built-in universe by name, or a comma separated symbol list (sectors
    are looked up in the built-in map, 'Other' when unknown)."""
    base = NIFTY50 if builtin is None else builtin
    spec = (spec or builtin_names[0]).strip()
    if spec.lower() in builtin_names:
        return dict(base)
    out = {}
    for sym in spec.split(","):
        sym = sym.strip().upper()
        if sym:
            out[sym] = base.get(sym, "Other")
    return out
