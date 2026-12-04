# QuantScreener

Real-time index forecasts, options analytics (India) and equity research for the **Indian (NSE)** and **US (NYSE / Nasdaq)** markets, in one self-hosted app. A switch in the dashboard header moves between the two markets.

| | India (NSE) | US (NYSE / Nasdaq) |
|---|---|---|
| Index forecast | **Nifty 50**: rest of today on 5-minute bars, next 10 sessions | **S&P 500**: the same |
| Options desk | Nifty weekly options: chain, PCR, max pain, EV-ranked strategies | not covered: US is equities only |
| Stock screener | Nifty 50 stocks (or your own list) | 86 large caps across all 11 sectors (or your own list) |
| Market context | Bank Nifty, India VIX, global cues, FII/DII flows | Nasdaq, Dow, Russell 2000, VIX, index futures, yields, dollar, crude |
| News | 9 Indian financial feeds | 10 US feeds (CNBC, MarketWatch, WSJ, Yahoo Finance, Seeking Alpha…) |
| Session | 09:15–15:30 IST, NSE holidays | 09:30–16:00 ET, NYSE holidays, 13:00 half-days, daylight saving |
| Costs in backtests | 0.25% round trip | 0.10% round trip |

* **Index forecast, refreshed every 5 minutes.** A live chart shows the rest of today on 5-minute bars and the next 10 sessions, each with a median path and 50% / 90% probability bands. Headline numbers: **today's close, tomorrow's close, next week**, each with P(up).
* **Options desk (India).** The live NSE option chain gives PCR, max pain, OI support and resistance, ATM IV and the implied move. Nine strategies are then ranked by **expected P&L per lot** under the model's forecast for expiry day, priced with live premiums.
* **Equity screener (both markets).** Every stock gets a 0–100 score from value (fair value vs price), quality, momentum and a machine-learned 10/15-day return forecast. It also gets an entry zone, target, stop and reward-to-risk ratio, and a flag when **results (earnings) fall inside the 10–15 session holding window**. Click a stock for fundamentals, a 15-session forecast cone and an **LLM-written analyst report**.
* **News engine.** Each market's feeds are scored for sentiment and impact and matched to stocks (US matching also understands `$TICKER` and `NASDAQ:TICKER`). A finance lexicon works with no key; with an xAI key, Grok scores headlines and writes a live market brief using web and X search.
* **Push alerts.** Undervalued buy setups, big forecast moves for the Nifty or the S&P 500, positive-EV Nifty option trades and high-impact news go to your phone (ntfy or Telegram), email, a webhook and the browser. Each alert names its market.
* **Backtests and a live track record.** Walk-forward backtests for every model in each market, plus a log of every forecast the app makes, scored against what actually happened.

> **Read this first.** No software predicts markets precisely, and anything claiming otherwise is selling something. This app produces *calibrated probabilities*: when it says "90% band", about 90% of outcomes should land inside. Each model is validated on held-out data, and its directional view is **shrunk toward zero** unless it has shown real out-of-sample skill. When there is no edge, the dashboard says so ("edge used 0%") rather than inventing a direction. Use the backtest and track-record tabs to judge how much to trust it. This is research tooling, not investment advice; it is not a SEBI- or SEC-registered adviser.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # optional: add API keys / notification settings
python -m quantscreener serve # open http://localhost:8000
```

The first run downloads about five years of history for the indices and every stock in both screeners, then trains the models. Expect a few minutes; the first market in `MARKETS` (India by default) is ready first. After that each market refreshes every 5 minutes during its own trading hours and every 30 minutes outside them.

### Run it online (your own private server)

The app is a single container, so any host that runs Docker works: Railway, Render, Fly.io, or a small VPS. It needs about 330 MB of memory at peak, so a 1 GB plan is enough; 2 vCPUs make the first refresh faster.

```bash
docker build -t quantscreener .
docker run -d --restart unless-stopped -p 8000:8000 -v qs-data:/app/data --env-file .env quantscreener
```

* **Set `APP_PASSWORD`** (and optionally `APP_USERNAME`, default `admin`) before it goes on the internet. The browser then asks for them on every page and API route. Serve it over HTTPS, as all the platforms above do by default, because the browser sends the password with each request.
* **Keep `/app/data` on a persistent volume.** The forecast log behind the track record, alerts and analyst reports live there.
* **Put your other settings in environment variables**, for example `XAI_API_KEY` and `NTFY_TOPIC`. Hosting platforms set `PORT` themselves, and the app follows it.
* **Point the platform's health check at `/api/health`.** It needs no login and reports whether each market has finished its first refresh.

### Choosing markets

| Setting | Default | Meaning |
|---|---|---|
| `MARKETS` | `IN,US` | Markets to run, in dashboard order. `IN` or `US` alone runs one. |
| `UNIVERSE` | `nifty50` | India screener: the Nifty 50, or a list of NSE symbols (`RELIANCE,TCS,INFY`). |
| `US_UNIVERSE` | `us_large_cap` | US screener: 86 built-in large caps, or a list of tickers in Yahoo form (`AAPL,MSFT,BRK-B`). |

The dashboard remembers the market you picked, and `?market=US` in the URL opens it directly.

### Offline demo

```bash
DATA_MODE=synthetic python -m quantscreener serve
# replay a trading session (the clock keeps ticking from this time, read as IST):
DATA_MODE=synthetic QS_FAKE_NOW=2026-12-03T11:00 python -m quantscreener serve
```

Synthetic mode generates a realistic fake market for each country, with volatility clustering, stock betas, a VIX that moves against the index, results dates, a Nifty option chain and news. Company names carry "(synthetic)" and none of the numbers are real. It's used by the tests, and it's useful for trying the UI without network access.

### Command line

```bash
python -m quantscreener once              # one refresh per market: index headline (+ Nifty options)
python -m quantscreener once -m US        # just the US
python -m quantscreener screen -m IN      # top of the India screener
python -m quantscreener backtest          # walk-forward backtests (JSON), every market
python -m quantscreener report TCS        # analyst report; the market comes from the symbol
python -m quantscreener report NVDA
python -m pytest                          # test suite (runs offline)
```

### API

Every data route takes `?market=IN` or `?market=US` (default: the first market): `/api/forecast`, `/api/market` (cues and flows), `/api/screener`, `/api/news`, `/api/backtests`, `/api/track-record`, `/api/status` and `POST /api/refresh`. `/api/options` is India only. `/api/stock/{symbol}` and `POST /api/stock/{symbol}/report` work out the market from the symbol. `/api/markets` lists the markets, `/api/alerts` returns alerts from all of them, and `/api/stream` pushes server-sent events when a market updates. `/api/nifty/forecast` remains as an alias for the India forecast.

## API keys and data sources

| What | Key needed? | Used for |
|---|---|---|
| Yahoo Finance (via `yfinance`) | no | prices for both markets (daily + 5-min, delayed), fundamentals, results dates, global cues |
| NSE website | no | Nifty option chain, FII/DII flows |
| RSS, India: ET, Moneycontrol, Mint, Business Standard, NDTV Profit, Google News | no | Indian news |
| RSS, US: CNBC, MarketWatch, WSJ Markets, Yahoo Finance, Seeking Alpha, Investing.com, Google News | no | US news |
| **xAI Grok** (`XAI_API_KEY`) | optional | headline scoring, live market brief (web + X search), analyst reports |
| Anthropic Claude (`ANTHROPIC_API_KEY`) | optional | deeper analyst reports (preferred over Grok for reports when both are set) |
| ntfy / Telegram / SMTP / webhook | optional | push notifications |

**Adding more data later.** Every price source sits behind one small interface (`quantscreener/data/base.py: MarketDataProvider`, Yahoo-style symbols such as `RELIANCE.NS`, `AAPL`, `^NSEI`). For true real-time data, implement it for a broker or data API and select it in `data/__init__.py`. For India that could be Zerodha Kite Connect, Upstox, Dhan or Angel SmartAPI; for the US, Alpaca, Polygon or Interactive Brokers. Everything else (models, options, alerts, dashboard) keeps working.

### Getting alerts on your phone (2 minutes)

1. Install the **ntfy** app (Android/iOS) and subscribe to a hard-to-guess topic, e.g. `qs-7f3k9-alerts`.
2. Put `NTFY_TOPIC=qs-7f3k9-alerts` in `.env` and restart.
3. Press **Test alert** in the dashboard.

Alerts look like this (illustrative numbers):
> **India BUY setup: ICICIBANK (Strong buy candidate)**
> ICICIBANK (Financials) score 78/100 at ₹1,245. Fair value ₹1,480 (+18.9% upside). Buy zone ₹1,232-₹1,245; 10-day target ₹1,312 (+5.4%), stop ₹1,190, reward/risk 1.9. Model P(up in 10d) 61%.

US alerts read the same in dollars. When results are due inside the holding window, the alert adds "Results due in N sessions … expect a gap". Price-based alerts are only sent while that market is open or in the hour before it opens; news alerts go out at any time.

## How it works

```
markets.py   the two markets: exchange calendar, index, VIX, currency, costs, universe, cues
data/        live (Yahoo + NSE) and synthetic providers; NSE and NYSE calendars (holidays, half-days, DST)
universe.py  Nifty 50 and US large-cap lists, index and cue symbols
features.py  technical/vol/VIX/global-cue features (strictly no look-ahead; tested)
models/      forecaster.py   multi-horizon probabilistic forecaster
             index.py        intraday + daily index paths, today/tomorrow/next-week
             backtest.py     walk-forward evaluation
options/     analytics.py    Black-Scholes, greeks, IV, PCR, max pain, OI walls
             strategies.py   EV ranking of strategies under the forecast
equity/      screener.py     valuation, quality, momentum, panel ML model, trade plans, results dates, backtest
news/        engine.py       RSS ingestion per market, sentiment (lexicon or Grok), stock mapping
llm/         client.py       Grok + Claude clients with rate limiting
alerts.py    alert rules;  notify/channels.py  ntfy/Telegram/email/webhook/browser
engine.py    one refresh loop per market; compute.py the shared model thread
api.py       FastAPI + SSE;  web/  the dashboard
```

**Forecasting.** For each horizon (5-minute bars: 1 to a full session ahead, 75 bars on the NSE and 78 on the NYSE; sessions: 1 to 11 ahead) the model predicts the volatility-normalised return. It uses an ensemble of a shallow gradient-boosted tree model and ridge regression. Volatility is a blend of EWMA realised vol and the market's VIX (India VIX or CBOE VIX), so the bands widen and narrow with the regime. The ensemble's view is shrunk toward zero by a factor chosen on a chronologically later, *purged* validation split. The bands come from **split-conformal calibration**: empirical quantiles of the validation residuals, which captures fat tails and skew. While the market is open, today's close comes from the intraday model, and later sessions are chained on from it. News sentiment shifts the 1-day median by at most 0.15σ, a deliberately small prior until enough logged history exists to fit it.

**Options (India).** The forecast distribution for expiry-day close is centred on the market forward, so a forecast with no view produces ≈₹0 EV for every strategy. The test suite checks this to within 1% of premium. Strategy payoffs are then integrated over that distribution using live chain premiums and costs. A positive EV therefore means the model genuinely disagrees with the market, usually on volatility (forecast range narrower or wider than implied), sometimes on direction.

**Screener.** For each market, one panel model is trained on all its stocks' histories to predict each stock's 10/15-day return *relative to the universe*. Its weight in the composite score scales with its validated cross-sectional IC, so an unproven model can't dominate. Fair value is the median of three estimates: a sector-relative P/E value, a growth-adjusted (Graham-style) multiple and the analyst consensus target. The walk-forward backtest buys the top 5 every 10 sessions after the market's round-trip costs. It tests the price/ML leg only, because free fundamentals aren't point-in-time.

**One model thread.** scikit-learn's gradient boosting uses OpenMP, and every Python thread that trains a model gets its own OpenMP worker team. With two markets refreshing, stock pages and backtests, those teams would outnumber the CPUs and every fit would run about 4× slower. So all model fitting goes through one compute thread (`compute.py`), and network I/O stays on each market's own thread. Stock pages go first, then refreshes (the default market first), then backtests, which pause between steps to let urgent work through.

## Honest limitations

* Yahoo's intraday data is delayed, and NSE's site throttles scrapers. For serious intraday use in either market, plug in a broker or data feed (above).
* Fundamentals from Yahoo are current snapshots, so value and quality factors can't be backtested without look-ahead bias. Only the price/ML component is backtested.
* The US screener covers 86 large caps, not the whole S&P 500, to keep refreshes quick and the free data sources unthrottled. Set `US_UNIVERSE` to your own list.
* US options are deliberately not covered.
* NYSE holidays and half-days come from the exchange's rules, so they need no upkeep unless the exchange adds a special closure (add it to `NYSE_SPECIAL_CLOSURES` in `data/base.py`). NSE holidays and the Nifty lot size change every year: update `NSE_HOLIDAYS` and `NIFTY_LOT_SIZE` (in `.env`) from NSE circulars.
* The app **does not place orders**. Automated execution needs broker integration, risk limits and human sign-off. Build it only after the live track record has earned it.

## Tests

`python -m pytest` runs 33 offline tests. They cover:
* **Options:** put-call parity, IV round-trips and greeks, exact breakevens, and that a fairly priced chain shows no free lunch.
* **Models:** features have no look-ahead; a random walk gets no fake edge, with about 90% band coverage; a planted signal is found.
* **Calendars:** NYSE holidays, half-days and daylight saving.
* **News:** sentiment directions and ticker matching for both markets.
* **Live data:** parsers checked against canned Yahoo/NSE payloads for both markets.
* **Engine and API:**
  * prediction-log scoring and the compute queue's priorities;
  * a full refresh of both markets, then every API route;
  * every forecast point falls inside its own exchange's sessions;
  * with a password set, every route except the health check needs the login.
