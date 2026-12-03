"""Symbol universe. Index constituents change twice a year; override with the
UNIVERSE setting (comma separated NSE symbols) if this list drifts."""
from __future__ import annotations

NIFTY_INDEX = "^NSEI"
BANKNIFTY_INDEX = "^NSEBANK"
INDIA_VIX = "^INDIAVIX"

# Global cues that lead the Indian open.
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


def yahoo_symbol(nse_symbol: str) -> str:
    if nse_symbol.startswith("^") or "=" in nse_symbol or nse_symbol.endswith(".NS"):
        return nse_symbol
    return f"{nse_symbol}.NS"


def get_universe(spec: str) -> dict[str, str]:
    spec = (spec or "nifty50").strip()
    if spec.lower() == "nifty50":
        return dict(NIFTY50)
    out = {}
    for sym in spec.split(","):
        sym = sym.strip().upper()
        if sym:
            out[sym] = NIFTY50.get(sym, "Other")
    return out
