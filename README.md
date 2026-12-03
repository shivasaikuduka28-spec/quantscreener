# QuantScreener

Real-time Nifty forecasting, options analytics and equity research in one self-hosted app.

* **Nifty forecast, refreshed every 5 minutes.** A live chart shows the rest of today on 5-minute bars and the next 10 sessions, each with a median path and 50% / 90% probability bands. Headline numbers: **today's close, tomorrow's close, next week**, each with P(up).
* **Options desk.** The live NSE option chain gives PCR, max pain, OI support and resistance, ATM IV and the implied move. Nine strategies are then ranked by **expected P&L per lot** under the model's forecast for expiry day, priced with live premiums.
* **Equity screener.** Every Nifty 50 stock gets a 0–100 score from value (fair value vs price), quality, momentum and a machine-learned 10/15-day return forecast. Each stock also gets an entry zone, target, stop and reward-to-risk ratio. Click a stock for fundamentals, a 15-session forecast cone and an **LLM-written analyst report**.
* **News engine.** Nine Indian financial RSS feeds are scored for sentiment and impact. A finance lexicon works with no key; with an xAI key, Grok scores headlines and writes a live market brief using web and X search.
* **Push alerts.** Undervalued buy setups, big forecast moves, positive-EV option trades and high-impact news go to your phone (ntfy or Telegram), email, a webhook and the browser.
* **Backtests and a live track record.** Walk-forward backtests for every model, plus a log of every forecast the app makes, scored against what actually happened.

> **Read this first.** No software predicts markets precisely, and anything claiming otherwise is selling something. This app produces *calibrated probabilities*: when it says "90% band", about 90% of outcomes should land inside. Each model is validated on held-out data, and its directional view is **shrunk toward zero** unless it has shown real out-of-sample skill. When there is no edge, the dashboard says so ("edge used 0%") rather than inventing a direction. Use the backtest and track-record tabs to judge how much to trust it. This is research tooling, not investment advice; it is not a SEBI-registered adviser.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # optional: add API keys / notification settings
python -m quantscreener serve # open http://localhost:8000
```

The first refresh downloads ~5 years of data and trains the models, which takes about 1–2 minutes. After that the dashboard updates itself every 5 minutes during market hours (09:15–15:30 IST) and every 30 minutes outside them.

### Offline demo

```bash
DATA_MODE=synthetic python -m quantscreener serve
# replay a trading session (the clock keeps ticking from this time):
DATA_MODE=synthetic QS_FAKE_NOW=2026-12-03T11:00 python -m quantscreener serve
```

Synthetic mode generates a realistic fake market with volatility clustering, stock betas, an option chain and news. It's used by the tests, and useful for trying the UI without network access.

### Command line

```bash
python -m quantscreener once        # one refresh, prints the Nifty headline + top option strategies
python -m quantscreener screen      # top of the equity screener
python -m quantscreener backtest    # walk-forward backtests (JSON)
python -m quantscreener report TCS  # analyst report for one stock
python -m pytest                    # test suite (runs offline)
```

## API keys and data sources

| What | Key needed? | Used for |
|---|---|---|
| Yahoo Finance (via `yfinance`) | no | prices (daily + 5-min, ~1 min delayed), fundamentals, global cues |
| NSE website | no | Nifty option chain, FII/DII flows |
| RSS: ET, Moneycontrol, Mint, Business Standard, NDTV Profit, Google News | no | news |
| **xAI Grok** (`XAI_API_KEY`) | optional | headline scoring, live market brief (web + X search), analyst reports |
| Anthropic Claude (`ANTHROPIC_API_KEY`) | optional | deeper analyst reports (preferred over Grok for reports when both are set) |
| ntfy / Telegram / SMTP / webhook | optional | push notifications |

**Adding more data later.** Every price source sits behind one small interface (`quantscreener/data/base.py: MarketDataProvider`). For true tick-by-tick data, implement it for a broker API: Zerodha Kite Connect, Upstox, Dhan or Angel SmartAPI. Set the provider in `data/__init__.py` and everything else (models, options, alerts, dashboard) keeps working.

### Getting alerts on your phone (2 minutes)

1. Install the **ntfy** app (Android/iOS) and subscribe to a hard-to-guess topic, e.g. `qs-7f3k9-alerts`.
2. Put `NTFY_TOPIC=qs-7f3k9-alerts` in `.env` and restart.
3. Press **Test alert** in the dashboard.

Alerts look like:
> **BUY setup: ICICIBANK (Strong buy candidate)** _(illustrative numbers)_
> ICICIBANK (Financials) score 78/100 at ₹1,245. Fair value ₹1,480 (+18.9% upside). Buy zone ₹1,232-₹1,245; 10-day target ₹1,312 (+5.4%), stop ₹1,190, reward/risk 1.9. Model P(up in 10d) 61%.

## How it works

```
data/        live (Yahoo + NSE) and synthetic providers, NSE calendar & expiries
features.py  technical/vol/VIX/global-cue features (strictly no look-ahead; tested)
models/      forecaster.py   multi-horizon probabilistic forecaster
             nifty.py        intraday + daily Nifty paths, today/tomorrow/next-week
             backtest.py     walk-forward evaluation
options/     analytics.py    Black-Scholes, greeks, IV, PCR, max pain, OI walls
             strategies.py   EV ranking of strategies under the forecast
equity/      screener.py     valuation, quality, momentum, panel ML model, trade plans, backtest
news/        engine.py       RSS ingestion, sentiment (lexicon or Grok), stock mapping
llm/         client.py       Grok + Claude clients with rate limiting
alerts.py    alert rules;  notify/channels.py  ntfy/Telegram/email/webhook/browser
engine.py    the refresh loop; api.py FastAPI + SSE; web/ the dashboard
```

**Forecasting.** For each horizon (5-minute bars: 1→75 ahead; sessions: 1→11 ahead) the model predicts the volatility-normalised return. It uses an ensemble of a shallow gradient-boosted tree model and ridge regression. Volatility is a blend of EWMA realised vol and India VIX, so the bands widen and narrow with the regime. The ensemble's view is shrunk toward zero by a factor chosen on a chronologically later, *purged* validation split. The bands come from **split-conformal calibration**: empirical quantiles of the validation residuals, which captures fat tails and skew. While the market is open, today's close comes from the intraday model, and later sessions are chained on from it. News sentiment shifts the 1-day median by at most 0.15σ, a deliberately small prior until enough logged history exists to fit it.

**Options.** The forecast distribution for expiry-day close is centred on the market forward, so a forecast with no view produces ≈₹0 EV for every strategy. The test suite checks this to within 1% of premium. Strategy payoffs are then integrated over that distribution using live chain premiums and costs. A positive EV therefore means the model genuinely disagrees with the market, usually on volatility (forecast range narrower or wider than implied), sometimes on direction.

**Screener.** One panel model is trained on all stocks' histories to predict each stock's 10/15-day return *relative to the universe*. Its weight in the composite score scales with its validated cross-sectional IC, so an unproven model can't dominate. Fair value is the median of the sector-relative P/E value, a growth-adjusted (Graham-style) multiple and the analyst consensus target. The walk-forward backtest buys the top 5 every 10 sessions after 0.25% round-trip costs. It tests the price/ML leg only, because free fundamentals aren't point-in-time.

## Honest limitations

* Yahoo's intraday data is delayed by about a minute and NSE's site throttles scrapers. For serious intraday use, plug in a broker feed (above).
* Fundamentals from Yahoo are current snapshots, so value and quality factors can't be backtested without look-ahead bias. Only the price/ML component is backtested.
* NSE holidays and the Nifty lot size change over time; update `NSE_HOLIDAYS` in `data/base.py` and `NIFTY_LOT_SIZE` in `.env` from NSE circulars.
* The app **does not place orders**. Automated execution needs broker integration, risk limits and human sign-off. Build it only after the live track record has earned it.

## Tests

`python -m pytest` runs 25 offline tests. They cover put-call parity, IV round-trips and greeks, and exact breakevens. They check that a fairly priced chain shows no free lunch, that features have no look-ahead, and that a random walk gets no fake edge with ~90% band coverage while a planted signal is found. They also cover news sentiment directions, live-data parsers against canned Yahoo/NSE payloads, prediction-log scoring, and a full engine cycle plus every API route.
