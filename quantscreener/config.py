"""Central configuration, read from environment variables / a .env file.

Every external service is optional. Anything without a key is skipped and the
app degrades gracefully (e.g. news sentiment falls back to the built-in lexicon
when no Grok key is set).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore",
                                      populate_by_name=True)

    # "live" pulls Yahoo Finance / NSE / RSS. "synthetic" generates realistic
    # fake data so the whole pipeline can run offline (demos, tests, CI).
    data_mode: str = "live"

    # Refresh cadence of the engine during market hours (seconds).
    refresh_seconds: int = 300
    # Cadence outside market hours (news + overnight cues only).
    offhours_refresh_seconds: int = 1800
    # Equity screener is heavier; refresh it less often.
    screener_refresh_seconds: int = 3600

    # Markets to run, in dashboard order. IN = NSE (Nifty forecasts, options,
    # stock screener); US = NYSE/Nasdaq (S&P 500 outlook, stock screener; no options).
    markets: str = "IN,US"

    # India screener universe. "segments" (default) = large, mid and small caps,
    # each ranked on its own: Nifty 100, Nifty Midcap 100 and Nifty Smallcap 100,
    # downloaded from NSE and cached for a week. Choose the lists with e.g.
    # "large:nifty100,mid:midcap150,small:smallcap250" (= the Nifty 500), or use
    # "nifty50" (built-in list) or a comma separated list of NSE symbols.
    universe: str = "segments"
    # US screener universe: "us_large_cap" (86 built-in large caps) or a comma
    # separated list of tickers, e.g. "AAPL,MSFT,NVDA".
    us_universe: str = "us_large_cap"
    # stale fundamentals refetched per hour (each refresh on GitHub Actions is a
    # new process, so per refresh there); missing ones are always fetched
    fundamentals_refetch_per_hour: int = 60

    # --- LLM / news -------------------------------------------------------
    xai_api_key: str = ""            # Grok (https://console.x.ai)
    xai_model: str = "grok-4.7"
    xai_fast_model: str = "grok-4.20-0309-non-reasoning"  # headline scoring and the brief; "" = use xai_model
    xai_base_url: str = "https://api.x.ai/v1"
    anthropic_api_key: str = ""      # optional second LLM for analyst notes
    anthropic_model: str = "claude-opus-5-5"
    llm_max_calls_per_hour: int = 30
    # Spend controls, counted in the database so restarts can't reset them (0 = no cap)
    llm_daily_budget_usd: float = 1.0
    llm_monthly_budget_usd: float = 20.0
    # List prices used to estimate spend (USD). xAI's own per-call cost is used when it reports one.
    # Defaults are on the high side so spend is not understated; update them from your provider's price page.
    xai_price_input_per_m: float = 3.0
    xai_price_cached_input_per_m: float = 0.75
    xai_price_output_per_m: float = 15.0
    xai_price_search_per_k: float = 5.0        # per 1,000 web/X search tool calls
    anthropic_price_input_per_m: float = 4.0   # Claude Opus 5.5
    anthropic_price_cache_read_per_m: float = 0.20
    anthropic_price_output_per_m: float = 20.0
    anthropic_price_search_per_k: float = 10.0
    # Other running costs to show on the Costs tab, e.g. "VPS:6,Domain:1.2" (USD a month)
    cost_fixed_monthly: str = ""
    valuation_reviews_per_cycle: int = 4  # LLM news checks of shocked stocks and top picks per refresh
    news_lookups: int = 12           # searches per market and refresh for the reason of a move nothing stored explains (Google refuses after about 24 in a row; 0 = off)

    # --- Notifications ------------------------------------------------------
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    ntfy_topic: str = ""             # push to phone via the free ntfy.sh app
    ntfy_server: str = "https://ntfy.sh"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    alert_email_to: str = ""
    webhook_url: str = ""            # generic JSON webhook (Slack/Discord/etc.)

    # --- Alert thresholds ---------------------------------------------------
    # forecast index move (Nifty / S&P 500) that triggers an alert; the old
    # ALERT_NIFTY_MOVE_PCT name is still accepted
    alert_index_move_pct: float = Field(0.8, validation_alias=AliasChoices("alert_index_move_pct",
                                                                          "alert_nifty_move_pct"))
    alert_news_sentiment: float = 0.6        # |sentiment| of a high-impact headline
    alert_cooldown_minutes: int = 120
    alert_morning_brief: bool = True         # one summary push per market, in the hour before the open
    # An options idea is pushed only while the desk's backtest shows an edge: a
    # t-statistic of at least this. 0 = push every idea, proven or not.
    alert_options_min_t: float = 2.0

    # --- Data sources -------------------------------------------------------
    # Yahoo Finance throttle (requests per second, shared by every thread).
    # Yahoo publishes no limits; it slows down busy IPs, cloud servers most.
    yahoo_requests_per_second: float = 2.0
    # Real-time quotes over Yahoo's streaming websocket (no REST requests).
    yahoo_stream: bool = True
    # Upstox read-only Analytics Token (free, valid one year, no daily login):
    # account.upstox.com/developer/apps -> Analytics. When set, the Nifty
    # option chain comes from Upstox, which works on cloud servers that the
    # NSE website blocks; NSE stays the fallback. A daily access token works too.
    upstox_analytics_token: str = Field("", validation_alias=AliasChoices(
        "upstox_analytics_token", "upstox_access_token"))

    # --- Models -------------------------------------------------------------
    # Volatility model behind the daily bands (index and stock pages): "garch"
    # (GJR-GARCH, from the arch package; narrower bands at the same coverage in
    # walk-forward tests on real S&P 500 / NASDAQ data) or "ewma".
    daily_vol_model: str = "garch"
    # Volatility model behind the intraday (5-minute) bands: "session[:days]"
    # knows the overnight gap and the intraday pattern (busy open and close);
    # its daily level has a half-life of `days`. In walk-forward tests on 60
    # days of live Nifty and S&P 500 bars it scored 14-25% better than "ewma"
    # on the next-hour and today-close bands (README, "Validated on real data").
    intraday_vol_model: str = "session:1"

    # --- Options ------------------------------------------------------------
    nifty_lot_size: int = 65                 # verify against the current NSE circular
    risk_free_rate: float = 0.065
    weekly_expiry_weekday: int = 1           # 0=Mon ... 1=Tue (NSE Nifty weekly expiry)
    # Backtest the options desk on NSE's end-of-day F&O bhavcopies (real
    # option prices) over this many trading days, once a day; 0 turns it off.
    # The files start in July 2024; the first run downloads ~1-2 MB per day
    # from nsearchives.nseindia.com.
    options_backtest_days: int = 750
    # The desk paper-trades only expiries 1..N sessions away, because you trade
    # 1-2 days ahead. Longer ones did neither better nor worse in the backtest
    # (README, "Validated on real data"). 0 = any expiry.
    options_max_sessions: int = 2

    # --- Storage ------------------------------------------------------------
    db_path: str = str(ROOT / "data" / "quantscreener.db")
    cache_dir: str = str(ROOT / "data" / "cache")
    nse_history_dir: str = ""                # NSE's daily price files behind the ranking (default: nse_history in cache_dir)

    host: str = "0.0.0.0"
    port: int = 8000              # hosting platforms set PORT

    # --- Login --------------------------------------------------------------
    # Set APP_PASSWORD whenever the app is reachable from the internet: every
    # page and API route then asks for this username and password (HTTP Basic
    # auth, so use HTTPS). /api/health stays open for the host's health checks.
    app_username: str = "admin"
    app_password: str = ""

    @property
    def synthetic(self) -> bool:
        return self.data_mode.lower() == "synthetic"


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    Path(s.db_path).parent.mkdir(parents=True, exist_ok=True)
    Path(s.cache_dir).mkdir(parents=True, exist_ok=True)
    return s
