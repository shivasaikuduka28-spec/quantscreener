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
* **Options desk (India).** The live NSE option chain gives PCR, max pain, OI support and resistance, ATM IV and the implied move. Nine strategies are then ranked by **expected P&L per lot** under the model's forecast for expiry day, priced with live premiums. The ranking is backtested on a year of **real NSE closing option prices** (the exchange's daily F&O files). The paper desk trades only expiries 1–2 sessions away: the forecast's direction skill is real only that close in, and entries further out lost money in the backtest.
* **Scheduled events.** RBI and Fed rate decisions, US inflation (CPI) and jobs reports, and India's Union Budget, from the official calendars. The forecast tiles and the daily path flag the sessions they land in, and the options desk lists those before expiry: option prices include them, the forecast's range does not.
* **Equity screener (both markets).** Every stock gets a 0–100 score from value (fair value vs price), quality, momentum and a machine-learned 10/15-day return forecast. It also gets an entry zone, target, stop and reward-to-risk ratio, and a flag when **results (earnings) fall inside the 10–15 session holding window**. Click a stock for fundamentals, a 15-session forecast cone and an **LLM-written analyst report**.
* **Compared with other forecasts.** Next to each forecast sit the market's own forecasts of the same closes, for Nifty 50, Bank Nifty and Sensex, and for the S&P 500 and Nasdaq 100. The options market's range comes from at-the-money implied volatility (NSE) or the volatility index (India VIX, VIX1D, VIX, VXN). For the S&P 500 and Nasdaq-100 next close, there are also the Kalshi crowd's odds from its regulated daily range markets. A random walk sets the floor. Every source is logged and scored on the actual close, only on closes we also forecast, so you can see whether we beat the market's own forecast. The screener adds the same comparison for stocks on the right: the 10-session range each stock's options price (NSE's daily F&O file for India, Yahoo option chains for the US) and Wall Street's consensus target and rating. Daily snapshots are scored after 10 sessions: rank correlation with the actual returns, ours vs the Street's, and range coverage, ours vs the options market's.
* **Indian large, mid and small caps.** The India screener covers the Nifty 100 (large caps), Nifty Midcap 100 and Nifty Smallcap 100, about 300 companies, downloaded from NSE's own index files and cached for a week, so index changes flow in by themselves. Each segment is ranked against itself, so a small cap is compared with small caps, not with Reliance. Pick other cuts with `UNIVERSE`, e.g. `large:nifty100,mid:midcap150,small:smallcap250` for the whole Nifty 500, or `nifty50` for the old list.
* **Swing trades.** Stocks with every strong signal (buy rating, fair value above the price, 10-session odds of a rise of 50% or better, above the 200-day average, no results or unexplained shock) that also swing enough to trade: a buy level where the stock has typically dipped below its 20-day average, a sell level where it has typically risen above it, and a stop. Each stock's past year is replayed with exactly that rule, and only stocks where it worked (4+ trades, 55%+ won, positive average, a 3%+ swing) are listed. A push goes out when one reaches its buy level. `/api/swing?market=`.
* **Daily picks.** Each trading day, in the hour before the open, up to 3 large-, 3 mid- and 3 small-cap buy candidates (5 in the US) (reward/risk of 1.2 or more, no results due within 10 sessions) are written down with a buy zone, target and stop, pushed as an alert, and never edited. Every refresh marks each earlier pick: target hit, stopped out, closed after 10 sessions, still open, or not entered (it opened past the stop or the target). `/api/picks?market=`.
* **Refreshes every 10 minutes.** GitHub's own schedule is best effort and fired the deploy only 1-3 times a day, so `ticker.yml` stays awake through each session and starts a refresh every 10 minutes itself.
* **Costs tab.** What the product spends, month to date and projected: every AI call priced and logged by provider, task and day, plus GitHub Actions minutes, any fixed costs (`COST_FIXED_MONTHLY`, e.g. `VPS:6`) and the free services, in dollars and rupees. AI spend is capped at $1 a day and $20 a month by default (`LLM_DAILY_BUDGET_USD`, `LLM_MONTHLY_BUDGET_USD`). The caps are counted in the database, so restarts (every run on GitHub Actions) can't reset them.
* **News-checked fair value.** A stock that moves far more than its beta and usual volatility explain (a market-adjusted shock) is investigated: the LLM searches current news (Grok with live web and X search, or Claude with web search) and classifies the cause as structural, temporary or noise. It also estimates the change in intrinsic value and says whether the analysts' consensus target predates the news. The fair value is cut or raised by that estimate times its confidence. Until a shock is checked, the consensus leg can't raise the value and buy signals are held. A structural hit, or a drop the news doesn't justify, is pushed as an alert. The screener's top picks get the same check once a day.
* **News engine.** Each market's feeds are scored for sentiment and impact and matched to stocks (US matching also understands `$TICKER` and `NASDAQ:TICKER`). A finance lexicon works with no key; with an xAI key, Grok scores headlines and writes a live market brief using web and X search.
* **Push alerts.** A **morning brief** for each market in the hour before the open: today's likely range, the overnight moves, FII/DII flows, the day's scheduled events, the options desk's pick (or why it is waiting) and the screener's top names. During the day: undervalued buy setups, big forecast moves for the Nifty or the S&P 500, positive-EV Nifty option trades (only for the expiries the desk trades, with its backtest record) and high-impact news. They go to your phone (ntfy or Telegram), email, a webhook and the browser, and each names its market.
* **Backtests and a live track record.** Walk-forward backtests for every model in each market, the options desk on a year of real NSE option prices, and classic momentum and low-volatility rules as a yardstick for the screener. Every forecast the app makes is logged and scored against what actually happened. Two paper-trading ledgers show whether the advice makes money:
  * every screener buy signal is entered at its price and closed at its target, stop or after 10 sessions, net of costs, against the index;
  * the options desk's top Nifty strategy is entered once a day while the weekly expiry is 1–2 sessions away (after 10:00 IST, only if its expected value survives slippage), held to expiry and settled at the Nifty close, net of costs.

> **Read this first.** No software predicts markets precisely, and anything claiming otherwise is selling something. This app produces *calibrated probabilities*: when it says "90% band", about 90% of outcomes should land inside. Each model is validated on held-out data, and its directional view is **shrunk toward zero** unless it has shown real out-of-sample skill. When there is no edge, the dashboard says so ("edge used 0%") rather than inventing a direction. Use the backtest and track-record tabs to judge how much to trust it. This is research tooling, not investment advice; it is not a SEBI- or SEC-registered adviser.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # optional: add API keys / notification settings
python -m quantscreener serve # open http://localhost:8000
```

The first run downloads about five years of history for the indices and every stock in both screeners, then trains the models. Expect a few minutes; the first market in `MARKETS` (India by default) is ready first. After that each market refreshes every 5 minutes during its own trading hours and every 30 minutes outside them.

To run it for your phone, on your laptop or on an always-on server, see [Deploy](#deploy).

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
python -m quantscreener check             # test every data source and alert channel from this machine
python -m quantscreener check --test-alert  # ...and send a test alert to your phone
python -m quantscreener once              # one refresh per market: forecast, Nifty options, events ahead, morning brief
python -m quantscreener once -m US        # just the US
python -m quantscreener screen -m IN      # top of the India screener
python -m quantscreener backtest          # walk-forward backtests (JSON), every market
python -m quantscreener options-backtest  # the Nifty options desk on a year of real NSE closing option prices
python -m quantscreener report TCS        # analyst report; the market comes from the symbol
python -m quantscreener snapshot site     # one refresh, then the dashboard as a static website in ./site
python -m quantscreener report NVDA
python -m quantscreener validate          # the daily model on real S&P 500 / NASDAQ history (offline, ~4 min)
python -m quantscreener validate --live   # the same on live Nifty 50 and S&P 500 history, plus the intraday model
python -m pytest                          # test suite (runs offline)
```

### API

Every data route takes `?market=IN` or `?market=US` (default: the first market): `/api/forecast`, `/api/market` (cues and flows), `/api/screener`, `/api/news`, `/api/backtests`, `/api/track-record`, `/api/signals` (paper trades of the screener's buy signals), `/api/benchmarks` (other forecasts of the same closes and how each scored), `/api/costs` (spend), `/api/status` and `POST /api/refresh`. `/api/options` and `/api/option-trades` (paper trades of the top option strategy) are India only. `/api/stock/{symbol}` and `POST /api/stock/{symbol}/report` work out the market from the symbol. `/api/markets` lists the markets, `/api/alerts` returns alerts from all of them, and `/api/stream` pushes server-sent events when a market updates. `/api/nifty/forecast` remains as an alias for the India forecast.

## API keys and data sources

| What | Key needed? | Used for |
|---|---|---|
| Yahoo Finance (via `yfinance`) | no | prices for both markets (daily + 5-min, delayed), fundamentals, results dates, global cues |
| Yahoo Finance streaming | no | real-time quotes for the indices and cues, with no polling (falls back to polling when blocked) |
| NSE website | no | Nifty option chain, FII/DII flows (works from home connections; NSE blocks most cloud servers) |
| **Upstox Analytics Token** (`UPSTOX_ANALYTICS_TOKEN`) | optional, free | Nifty option chain with Greeks on servers that NSE blocks (see [Deploy](#deploy)) |
| RSS, India: ET, Moneycontrol, Mint, Business Standard, NDTV Profit, Google News | no | Indian news |
| RSS, US: CNBC, MarketWatch, WSJ Markets, Yahoo Finance, Seeking Alpha, Investing.com, Google News | no | US news |
| **xAI Grok** (`XAI_API_KEY`) | optional | headline scoring, live market brief (web + X search), analyst reports |
| Anthropic Claude (`ANTHROPIC_API_KEY`) | optional | deeper analyst reports (preferred over Grok for reports when both are set) |
| ntfy / Telegram / SMTP / webhook | optional | push notifications |

**Free data, kept usable on a server.** Yahoo publishes no limits and slows down busy IP addresses, cloud servers most. So every Yahoo request goes through one throttle (`YAHOO_REQUESTS_PER_SECOND`, default 2), which pauses for 30 seconds to 15 minutes after a "too many requests" answer. Each price series is kept once, on disk, at the longest history any part of the app asked for. Refreshes download only the last few bars and merge them; a full download runs weekly, or at once when a dividend or split re-adjusts the history. When Yahoo fails or is paused, the last good data is served rather than nothing. The status line at the bottom of the dashboard shows when Yahoo is paused and where the option chain comes from.

**Adding more data later.** Every price source sits behind one small interface (`quantscreener/data/base.py: MarketDataProvider`, Yahoo-style symbols such as `RELIANCE.NS`, `AAPL`, `^NSEI`). For true real-time data, implement it for a broker or data API and select it in `data/__init__.py`. For India that could be Zerodha Kite Connect, Upstox, Dhan or Angel SmartAPI; for the US, Alpaca, Polygon or Interactive Brokers. Everything else (models, options, alerts, dashboard) keeps working.

### Getting alerts on your phone (2 minutes)

1. Install the **ntfy** app (Android/iOS) and subscribe to a hard-to-guess topic, e.g. `qs-7f3k9-alerts`.
2. Put `NTFY_TOPIC=qs-7f3k9-alerts` in `.env` and restart.
3. Press **Test alert** in the dashboard.

Alerts look like this (illustrative numbers):
> **India BUY setup: ICICIBANK (Strong buy candidate)**
> ICICIBANK (Financials) score 78/100 at ₹1,245. Fair value ₹1,480 (+18.9% upside). Buy zone ₹1,232-₹1,245; 10-day target ₹1,312 (+5.4%), stop ₹1,190, reward/risk 1.9. Model P(up in 10d) 61%.

US alerts read the same in dollars. When results are due inside the holding window, the alert adds "Results due in N sessions … expect a gap". Price-based alerts are only sent while that market is open or in the hour before it opens; news alerts go out at any time.

The morning brief arrives once a trading day per market, between an hour before the open and half an hour after it (`ALERT_MORNING_BRIEF=false` turns it off); `python -m quantscreener once` prints it at any time, for the next session once the market has closed. Illustrative numbers:
> **Nifty 50 today: 26,100-26,400 likely (50% range)**
> Close: median 26,250 (+0.21%), 90% range 25,900-26,600. P(up) 55%.
> Overnight: Nasdaq −1.6%, S&P 500 −1.2%, Crude oil +0.4%. India VIX 13.4.
> FII −1,235 cr, DII +2,346 cr (03-Dec-2026).
> Events for today's session: RBI policy decision 10:00.
> Options, expiry 2026-12-08 (2 sessions away): top pick Bull put spread, EV ₹400/lot, POP 70%. Backtest (103 trades on real NSE prices): made ₹650 a trade vs ₹1,090 expected, t +0.9 (below 2: could be luck).
> Screener: TCS 81, INFY 72.
> News tone negative (−0.18, 42 headlines).

## Deploy

Two facts decide where to run it:
* **NSE blocks cloud servers.** The free NSE option chain works from a home connection but usually not from a VPS or a cloud platform. On a server, use a free Upstox Analytics Token ([below](#upstox-analytics-token-nifty-option-chain-on-a-server)) for the option chain; everything else works from anywhere.
* **The US session runs 8:00 pm to 2:30 am IST** (7:00 pm to 1:30 am while US daylight saving time is on). To cover it and to send alerts while you sleep, the app must keep running.

| | Your laptop or PC | A small VPS in India |
|---|---|---|
| Cost | free | about $4-6 a month (DigitalOcean Bangalore, Vultr Mumbai or Bangalore, AWS Lightsail Mumbai). Oracle Cloud's Always Free tier (Mumbai, Hyderabad) costs nothing when it has capacity |
| Nifty option chain | NSE website works | add `UPSTOX_ANALYTICS_TOKEN` (free) |
| Runs while you sleep, phone alerts 24x5 | only while the PC is on | yes |
| Setup time | 5 minutes | 20 minutes |

**Recommendation:** start on your laptop today. Move to a VPS with an Upstox token when you want it running around the clock. Avoid free tiers that sleep when idle (Render's free plan, for example): the engine has to keep running to refresh and alert.

### Free on GitHub (no server)

`.github/workflows/deploy.yml` runs the app on GitHub's machines: every 10 minutes while the NSE or the NYSE is open (and in the hour before each opens), a job refreshes both markets, sends the alerts that are due (the morning brief included), and publishes the dashboard at **https://shivasaikuduka28-spec.github.io/quantscreener/**. The backtests rerun once a day after the NSE close. The database (track record, paper trades, alert history) carries over between runs in the Actions cache. NSE's website works from GitHub's machines, so the option chain needs no Upstox token.

One-time setup on GitHub:
1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. For phone alerts, **Settings → Secrets and variables → Actions → New repository secret**: `NTFY_TOPIC` (your ntfy topic). Optional: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, `XAI_API_KEY` (Grok), `ANTHROPIC_API_KEY`, `UPSTOX_ANALYTICS_TOKEN`.
3. **Actions → Deploy dashboard → Run workflow** for the first build (about 30 minutes with the backtests); after that it runs on its own.

Trade-offs: the site is public (it shows market data only) and has no password; GitHub can start scheduled jobs a few minutes late at busy times; the dashboard's Refresh, Test alert and analyst-report buttons are hidden, and stock detail pages exist for the screener's top 12 names per market. For a private, always-on app with every feature, use a VPS (below).

### On your laptop (Windows, macOS, Linux)

1. Install Python 3.11 or newer (Windows: `winget install Python.Python.3.13`) and Git, then get the code:
   ```bash
   git clone https://github.com/shivasaikuduka28-spec/quantscreener.git
   cd quantscreener
   git checkout claude/nifty-realtime-predictions-vjelz2
   ```
2. Start it. On Windows double-click `deploy\start-windows.bat`; on macOS or Linux run `./deploy/start.sh`. The first run:
   * installs the packages;
   * creates `.env` with a random password, printed once (the username is `admin`);
   * opens the dashboard at http://localhost:8000.

   On Windows the script also keeps the PC from sleeping while it runs.

   To see which data sources work from your connection, open a second terminal in the folder and run `.venv\Scripts\python -m quantscreener check` (Windows) or `.venv/bin/python -m quantscreener check` (macOS, Linux). Add `--test-alert` to send a test notification to your phone.
3. To open it on your phone, install Cloudflare's free `cloudflared` once (`winget install Cloudflare.cloudflared`). Then start with `deploy\start-windows.bat -Tunnel` or `./deploy/start.sh --tunnel`. It prints a public `https://....trycloudflare.com` address, protected by your password, which changes on every start. For a permanent private address, install Tailscale on the PC and the phone and open `http://<pc-name>:8000`.

### On a VPS (always on)

Ubuntu 24.04 with 1 vCPU and 1-2 GB of RAM is enough; peak memory is about 400 MB.

```bash
curl -fsSL https://get.docker.com | sh                     # Docker with Compose
git clone https://github.com/shivasaikuduka28-spec/quantscreener.git && cd quantscreener
git checkout claude/nifty-realtime-predictions-vjelz2
cp .env.example .env && nano .env      # APP_PASSWORD, UPSTOX_ANALYTICS_TOKEN, NTFY_TOPIC, XAI_API_KEY
docker compose --profile tunnel up -d                      # public https address, no domain needed;
docker compose logs tunnel | grep trycloudflare            # this prints it
# or, with your own domain whose DNS points at the server (ports 80 and 443 open):
DOMAIN=quant.example.com docker compose --profile https up -d
```

Then run `docker compose exec app python -m quantscreener check` to see which data sources work from the server (NSE's website usually doesn't; the Upstox token covers it).

* **Update:** `git pull && docker compose up -d --build`.
* **Back up the data** (forecast log, alerts, price cache): `docker compose exec app tar czf - -C /app/data . > qs-backup.tgz`.
* **Health checks:** point any uptime monitor at `/api/health`; it needs no login.
* **Without Compose:** run `docker build -t quantscreener .`, then `docker run -d --restart unless-stopped -p 8000:8000 -v qs-data:/app/data --env-file .env quantscreener`. Any platform that runs a container with a persistent volume works the same way (Railway, Fly.io, a paid Render instance); they set `PORT` themselves.

**Always set `APP_PASSWORD`** before the app is reachable from the internet. Serve it only over HTTPS (the tunnel and Caddy both do), because the browser sends the password with every request.

### Upstox Analytics Token (Nifty option chain on a server)

1. Open an Upstox account; it's free.
2. At account.upstox.com/developer/apps, open the **Analytics** tab and generate a token. It is read-only (it cannot place orders), lasts one year and needs no daily login.
3. Put it in `.env` as `UPSTOX_ANALYTICS_TOKEN=...` and restart. The status line at the bottom of the dashboard then shows `options: upstox`.

Generating a new token revokes the old one. If Upstox fails, the app falls back to the NSE website.

## How it works

```
markets.py   the two markets: exchange calendar, index, VIX, currency, costs, universe, cues
data/        live (Yahoo + NSE + Upstox) and synthetic providers; NSE and NYSE calendars (holidays, half-days, DST)
             cache.py   request throttle and disk cache;  stream.py  Yahoo real-time quotes;  upstox.py  option chain
             events.py  rate decisions, inflation and jobs reports, the Budget: when each lands and which close it moves
universe.py  Nifty 50 and US large-cap lists, index and cue symbols
features.py  technical/vol/VIX/global-cue features (strictly no look-ahead; tested)
models/      forecaster.py   multi-horizon probabilistic forecaster
             index.py        intraday + daily index paths, today/tomorrow/next-week
             backtest.py     walk-forward evaluation;  validate.py  the same on real index history
options/     analytics.py    Black-Scholes, greeks, IV, PCR, max pain, OI walls
             strategies.py   EV ranking of strategies under the forecast
equity/      screener.py     valuation, quality, momentum, panel ML model, trade plans, results dates, backtest
news/        engine.py       RSS ingestion per market, sentiment (lexicon or Grok), stock mapping
llm/         client.py       Grok + Claude clients with rate limiting
alerts.py    alert rules;  notify/channels.py  ntfy/Telegram/email/webhook/browser
engine.py    one refresh loop per market; compute.py the shared model thread
api.py       FastAPI + SSE;  web/  the dashboard
```

**Forecasting.** For each horizon (5-minute bars: 1 to a full session ahead, 75 bars on the NSE and 78 on the NYSE; sessions: 1 to 11 ahead) the model predicts the volatility-normalised return. It uses an ensemble of a shallow gradient-boosted tree model and ridge regression. Volatility for the daily models is a GJR-GARCH(1,1) forecast with Student-t errors (from the open-source `arch` package). It captures two things a plain moving average misses: volatility drifts back toward normal after a shock, and it rises more after falls than after rallies. Intraday models use a session-aware volatility model. It learns how much of a day's variance comes in the overnight gap and in each 5-minute slot (busy open and close, quiet midday), so the band to today's close covers only the bars left today and tomorrow's band includes the gap. Either is blended with the market's VIX (India VIX or CBOE VIX), so the bands widen and narrow with the regime. The ensemble's view is shrunk toward zero by a factor chosen on a chronologically later, *purged* validation split. It is then shrunk again in proportion to how many independent validation windows backed that choice, n / (n + 100). A one-session-ahead intraday model has only about 15 such windows in 60 days of bars, so its direction call stays near 50%. The bands come from **split-conformal calibration**: empirical quantiles of the validation residuals, which capture fat tails and skew, with a finite-sample correction that widens the tails when few independent windows back them. Overseas cues (US, Asian and European indices, futures, currencies) enter a forecast only if their session closed before the forecast is made, so nothing from the future leaks in. While the market is open, today's close comes from the intraday model, and later sessions are chained on from it. News sentiment shifts the 1-day median by at most 0.15σ, a deliberately small prior until enough logged history exists to fit it.

### Validated on real data

Every number here comes from a walk-forward test: each forecast is made by a model trained only on data before it, with a gap as long as the horizon so no training target overlaps the test. Nothing is tuned on the test period. The live-data numbers come from the [Live data check](#tests) run on 4 December 2026; it reruns after every push, and the dashboard's Backtests and Options tabs show the same tests on the running app's own data.

**Daily forecasts, Nifty 50 and S&P 500, December 2018 to December 2026** (`validate --live`, about 2,000 forecasts per row):

| Index | Horizon | 90% band coverage, EWMA → GARCH | 90% band width | Interval score (lower is better) | Brier skill vs a coin flip / vs the period's up-rate | Direction hit rate |
|---|---|---|---|---|---|---|
| Nifty 50 | 1 day | 89.5% → 89.6% | 3.04% → 2.96% | 4.34 → 4.20 (−3.4%) | +0.027 / +0.021 | 57.8% |
| Nifty 50 | 2 days | 90.0% → 90.1% | 4.65% → 4.47% | 6.09 → 5.80 (−4.7%) | +0.014 / +0.004 | 53.6% |
| Nifty 50 | 5 days | 89.7% → 89.0% | 7.34% → 7.18% | 10.10 → 9.80 (−2.9%) | +0.009 / −0.004 | 52.8% |
| S&P 500 | 1 day | 89.4% → 89.9% | 3.36% → 3.22% | 4.68 → 4.36 (−6.8%) | +0.021 / +0.013 | 54.6% |
| S&P 500 | 2 days | 89.8% → 89.9% | 4.83% → 4.70% | 6.38 → 6.13 (−3.9%) | +0.027 / −0.004 | 53.4% |
| S&P 500 | 5 days | 90.9% → 89.3% | 7.62% → 7.29% | 10.08 → 9.72 (−3.5%) | +0.021 / −0.022 | 52.3% |

The Brier skill compares the forecast's P(up) with two references. A coin flip (always 50%) is known in advance; the period's up-rate (54-60% of days here) is the usual reference but uses hindsight.

**Intraday forecasts, the last six weeks of 5-minute bars** (all Yahoo keeps), EWMA → the session-aware model the app uses:

| Index | Forecast | 90% band coverage | 90% band width | Interval score |
|---|---|---|---|---|
| Nifty 50 | next hour (12 bars) | 93.3% → 92.7% | 1.41% → 1.24% | 1.98 → 1.50 (−24.6%) |
| Nifty 50 | one session ahead (75 bars) | 97.5% → 97.3% | 4.63% → 4.70% | 4.82 → 4.88 (+1.2%) |
| Nifty 50 | today's close, from every bar | 97.6% → 93.5% | 2.87% → 2.12% | 2.93 → 2.41 (−17.7%) |
| S&P 500 | next hour (12 bars) | 89.9% → 87.9% | 1.34% → 1.25% | 2.67 → 2.09 (−21.8%) |
| S&P 500 | one session ahead (78 bars) | 86.9% → 88.8% | 5.36% → 5.47% | 6.59 → 6.58 (−0.2%) |
| S&P 500 | today's close, from every bar | 98.5% → 91.6% | 3.21% → 2.09% | 3.27 → 2.56 (−21.7%) |

Intraday P(up) scored between −0.010 and +0.017 against a coin flip: no direction skill, so the app keeps it near 50%.

**The options desk on real NSE closing option prices, 28 November 2025 to 30 November 2026** (`options-backtest`; P&L per one-lot position after slippage and ₹60 a leg; return on the capital at risk):

| Rule | Trades | Win rate | Total P&L | Return on risk | t |
|---|---|---|---|---|---|
| **The desk as it now trades: top pick with positive expected value, expiry 1-2 sessions away** | 103 | 53.4% | +₹66,970 | +8.4% | +0.9 |
| … entered 1 session before expiry | 51 | 56.9% | +₹37,528 | +9.7% | +0.9 |
| … entered 2 sessions before expiry | 52 | 50.0% | +₹29,442 | +7.2% | +0.5 |
| … entered 3-5 sessions before expiry (no longer traded) | 130 | 41.5% | −₹138,692 | −14.1% | −1.3 |
| The desk at any expiry (the old rule) | 233 | 46.8% | −₹71,721 | −4.0% | −0.5 |
| Always a bear put spread | 246 | 48.0% | +₹223,486 | +19.4% | +1.4 |
| Always an iron condor | 243 | 77.8% | −₹32,580 | −1.2% | −0.3 |
| Always an ATM long call | 246 | 28.5% | −₹363,154 | −14.6% | −0.9 |

**The screener, December 2023 to November 2026** (`backtest`; after 0.25% / 0.10% round-trip costs):

| Rule | Nifty 50 stocks: CAGR, Sharpe | US large caps: CAGR, Sharpe |
|---|---|---|
| ML ranking: top 5 every 10 sessions | 7.5%, 0.49 | 26.0%, 1.04 |
| 12-1 momentum: top fifth, monthly | 15.0%, 0.85 | 27.7%, 1.13 |
| Low volatility: top fifth, monthly | 8.7%, 0.65 | 12.7%, 1.10 |
| Momentum + low volatility | 14.8%, 1.02 | 10.9%, 0.96 |
| Equal-weight universe (benchmark) | 13.8%, 0.99 | 21.6%, 1.56 |

**US index history bundled with the code, 2005-2018** (`validate`, offline; daily S&P 500 and NASDAQ Composite prices shipped inside the `arch` package; about 3,500 forecasts per row, through 2008):

| Index | Horizon | 90% band coverage, EWMA → GARCH | Average 90% band width | Interval score (lower is better) |
|---|---|---|---|---|
| S&P 500 | 1 day | 89.7% → 90.5% | 3.41% → 3.35% | 4.54 → 4.30 (−5.2%) |
| S&P 500 | 2 days | 89.9% → 90.6% | 4.64% → 4.49% | 6.02 → 5.65 (−6.1%) |
| S&P 500 | 5 days | 90.7% → 90.6% | 7.10% → 6.93% | 9.17 → 8.70 (−5.1%) |
| NASDAQ | 1 day | 89.8% → 90.4% | 3.83% → 3.80% | 5.06 → 4.88 (−3.4%) |
| NASDAQ | 2 days | 90.2% → 90.5% | 5.29% → 5.28% | 6.78 → 6.55 (−3.4%) |
| NASDAQ | 5 days | 90.2% → 90.7% | 8.32% → 8.22% | 10.48 → 10.15 (−3.1%) |

What this shows:
* **The ranges are honest.** On every daily test, live and offline, through 2008 and through 2020, the 90% band held 89-91% of outcomes. The interval score (band width plus 20× any miss) rewards ranges that are both tight and right; it is the measure that matters for option selling and position sizing.
* **GARCH makes the daily ranges sharper** in all twelve daily comparisons, which is why it is the default (`DAILY_VOL_MODEL=garch`). The **session-aware intraday model** cut the interval score by 18-25% for the next hour and today's close in both markets, and is the default (`INTRADAY_VOL_MODEL=session:1`).
* **Direction is a small edge, one day out, and nothing more.** The Nifty's next-day P(up) beat both references and called the direction 57.8% of the time over 1,966 days. Beyond one day, and intraday, P(up) adds little beyond knowing that markets rise slightly more often than they fall. The model shrinks its view toward 50% wherever it has not earned it.
* **No options rule has proved an edge.** Restricting the desk to expiries 1-2 sessions out (where the forecast's skill is, and how you trade) turned −4.0% into +8.4% on capital at risk. That restriction was chosen after seeing this backtest, and its t of +0.9 is well within luck: |t| above about 2 would be needed. The desk's expected P&L also ran ahead of what it made (₹1,090 a trade expected, ₹650 made). Bearish structures won this year and bullish ones lost; that is how the Nifty moved, not anything the model knew. Paper-trade it and watch the live ledger before risking money.
* **The ML stock ranking has shown no skill:** its picks beat the universe's median stock 49-51% of the time. Plain 12-1 momentum did better in both markets and beat the equal-weight universe on return but not on risk-adjusted return, over 35 months of a survivorship-biased universe (see the limitations below). In the screener's score the ML leg gets its 30% weight only in proportion to its validated skill (the Screener tab shows how much it is using), so momentum, value and quality always carry at least 70% of it.

**Scheduled events.** Each event is stored at the moment its news lands, in its own time zone, and moves the first close after that moment in each market. A US report at 08:30 New York time moves that day's S&P 500 close and the next Nifty close, because the NSE has already shut; a Fed decision at 14:00 New York time lands at 00:30 IST, before the next Nifty session. The Nifty answers to the Fed and US data as well as the RBI and the Budget; the S&P 500 only to US events. The forecast does not model the events: its bands come from ordinary days, so on an event day the real range can be wider. Option prices do include them (implied volatility rises before a big announcement), which is why the options desk names the events before expiry: a forecast range narrower than the implied one is expected then, not an edge. The dates come from the Fed's FOMC calendar, the BLS release schedule and the RBI's MPC schedule, and need a yearly update in `quantscreener/data/events.py`. `check` warns three weeks before a list runs out.

**Options (India).** The forecast distribution for expiry-day close is centred on the market forward, so a forecast with no view produces ≈₹0 EV for every strategy. The test suite checks this to within 1% of premium. Strategy payoffs are then integrated over that distribution using live chain premiums and costs. A positive EV therefore means the model disagrees with the market, usually on volatility (forecast range narrower or wider than implied), sometimes on direction. It does not mean the model is right: in the backtest below the desk's expected P&L ran well ahead of what it made.

**Options backtest on real prices.** NSE publishes every F&O contract's closing price each day (the UDiFF bhavcopy, since July 2024). `python -m quantscreener options-backtest` downloads a year of them (1–2 MB a day, cached) and replays the desk. Each day a model trained only on data up to that close ranks the strategies for the next weekly expiry against that day's real closing premiums. The top pick is held to expiry and settled at the Nifty close, after slippage and costs. Every strategy is also settled every day, so the desk can be compared with simply trading one strategy. The t-statistics count expiries, not trades, because positions that settle on the same expiry share one outcome. The app reruns it once a day and shows it on the Options tab.

**Screener.** For each market, one panel model is trained on all its stocks' histories to predict each stock's 10/15-day return *relative to the universe*. Its weight in the composite score scales with its validated cross-sectional IC, so an unproven model can't dominate. The base fair value is the median of three estimates: a sector-relative P/E value, a growth-adjusted (Graham-style) multiple and the analyst consensus target (counted twice). All three move slowly, so `equity/review.py` adjusts it. It flags a shock when a stock's residual return against the index is at least 3.5 standard deviations over one day or five, and at least 5% in excess. Beta and volatility come from the 250 sessions before the 20-session window, and on pure noise this flags about 1% of stocks. Each shock, and each of the top 5 picks, is reviewed by the LLM against current news: up to 4 per refresh (`VALUATION_REVIEWS_PER_CYCLE`). The review is redone when a new shock appears, high-impact headlines change, or 24 hours pass. The fair value becomes base × (1 + intrinsic-value change × confidence). The 10-day trade-plan target is a different number: a one-standard-deviation move above the price model's forecast, for long setups only. The walk-forward backtest buys the top 5 every 10 sessions after the market's round-trip costs. It tests the price/ML leg only, because free fundamentals aren't point-in-time. As a yardstick, the same backtest runs three published rules with nothing fitted to the data: 12-1 momentum, low volatility, and both combined, each holding the top fifth of the universe for a month.

**Other forecasts (`benchmarks.py`).** For each index, ours and every other source forecast the same closes: the next one and the one 5 sessions out. Option and volatility-index ranges are lognormal around today's level, with the implied volatility scaled by the sessions of variance left (part of today plus each full session). They are risk-neutral, so they usually run a little wide and say nothing about direction, so they get no P(up). Kalshi's buckets are turned into a distribution: each bucket's bid/ask midpoint is normalised, the CDF is linear inside each bucket and the open tails are one bucket wide. Bank Nifty, Sensex and the Nasdaq 100 have no full forecaster, so their own forecast is the stock-page model: price history and the volatility index. Sensex has no NSE options, so its options column uses India VIX. The scorecard compares sources only on closes forecast within the same hour, by 50%/90% coverage, the quantile (pinball) loss and, where there is a P(up), the Brier score. Stock snapshots overlap from day to day, so their t-statistics count one independent window per 10 days.

**One model thread.** scikit-learn's gradient boosting uses OpenMP, and every Python thread that trains a model gets its own OpenMP worker team. With two markets refreshing, stock pages and backtests, those teams would outnumber the CPUs and every fit would run about 4× slower. So all model fitting goes through one compute thread (`compute.py`), and network I/O stays on each market's own thread. Stock pages go first, then refreshes (the default market first), then backtests, which pause between steps to let urgent work through.

## Honest limitations

* Yahoo's free data can lag by a minute or so, and Yahoo slows down busy IP addresses. The app throttles, caches and serves stale data rather than failing, but for serious intraday use in either market plug in a broker or data feed (above). NSE's website blocks most cloud servers; use the Upstox token there.
* Real-data validation covers December 2018 to December 2026 for the daily Nifty 50 and S&P 500 forecasts, but only the last six weeks or so for the intraday models (Yahoo keeps 60 days of 5-minute bars), and one year for the options desk (NSE's daily option files in this format start in July 2024). A year of weekly-option trades is too few to prove an edge either way; the t-statistics say how far to trust each line.
* The screener universes are today's index members, so the backtests miss stocks that dropped out of the index (survivorship bias). This flatters every strategy and the benchmark alike, momentum the most.
* Fundamentals from Yahoo are current snapshots, so value and quality factors can't be backtested without look-ahead bias. Only the price/ML component is backtested.
* The US screener covers 86 large caps, not the whole S&P 500, to keep refreshes quick and the free data sources unthrottled. Set `US_UNIVERSE` to your own list.
* US options are deliberately not covered as trades. US stock option prices are only read for their implied range.
* The comparison uses free, open sources only. Paid ratings (Zacks, TipRanks, Trendlyne and the like) are not scraped: their terms forbid it. Kalshi covers the S&P 500 and Nasdaq-100 next close only, and its data may be unavailable from some networks. India has no equivalent regulated crowd market.
* NYSE holidays and half-days come from the exchange's rules, so they need no upkeep unless the exchange adds a special closure (add it to `NYSE_SPECIAL_CLOSURES` in `data/base.py`). NSE holidays and the Nifty lot size change every year: update `NSE_HOLIDAYS` and `NIFTY_LOT_SIZE` (in `.env`) from NSE circulars. NSE's 2027 holiday list was not out on 4 December 2026 (it usually comes in mid-December); until it is added, those days count as sessions, and `check` warns about it in December.
* The scheduled events are typed in from the official calendars: Fed decisions to January 2028, US inflation and jobs reports to December 2027, RBI decisions to February 2027 (the RBI publishes its 2027-28 schedule around the end of March) and the 2027 Budget. The forecast does not model them; it only flags them.
* The app **does not place orders**. Automated execution needs broker integration, risk limits and human sign-off. Build it only after the live track record has earned it.

## Tests

GitHub Actions runs them on every push (`.github/workflows/tests.yml`). A second workflow, **Live data check** (`.github/workflows/live-check.yml`), runs the whole app against live market data on a GitHub runner: `check`, `validate --live`, a refresh cycle, the backtests, the options backtest on NSE's option files and every API route. It runs after every push and attaches the results to the commit as a check run called "Live data report" (the commit's checks on GitHub). Start it by hand from the Actions tab with "Run workflow".

`python -m pytest` runs 127 offline tests in one to three minutes. They cover:
* **Options:** put-call parity, IV round-trips and greeks, exact breakevens, and that a fairly priced chain shows no free lunch.
* **Models:** features have no look-ahead, overseas cues included; a random walk gets no fake edge, with about 90% band coverage; a planted signal is found; the small-sample correction widens tails backed by few independent windows.
* **Intraday volatility:** the session model learns a planted overnight share and the intraday U-shape; the band to today's close leaves out the overnight gap and tomorrow's includes it; the walk-forward today-close test scores exactly the path the dashboard draws.
* **Options backtest:** NSE's UDiFF files are parsed, cached once and holidays remembered; on Black-Scholes-priced chains, picks settle at the expiry-day close with slippage against us, only expiries 1–2 sessions out are traded, and t-statistics count expiries rather than trades.
* **News-checked fair value:** a planted 12% drop is found and measured against the market while pure noise isn't flagged; LLM answers are bounded; an unexplained drop can't raise the value; a structural review cuts it by impact × confidence; a review of an older shock doesn't count for a new one; reviews are cached, redone on a new shock or after 24 hours, and pushed once.
* **Other forecasts:** Kalshi buckets (cents or dollars) give the crowd's quantiles and P(up), and a thin book is rejected; the sessions left count part of today; implied vols are recovered from NSE closing prices; sources are compared only on shared closes; our own track record stays separate; the stock scorecard finds the source that ranked right.
* **Screener yardsticks:** the momentum rule finds a planted signal, pays costs on the names it changes, and respects the start date.
* **Real data:** on real S&P 500 history (2005-2018 out of sample) the 90% band covers 87-93% of outcomes, and GARCH beats EWMA on the interval score.
* **Calendars:** NYSE holidays, half-days and daylight saving.
* **News:** sentiment directions and ticker matching for both markets; off-topic headlines (films, lifestyle, gadgets) are dropped.
* **Events and alerts:** each event moves the first close after it lands (US data at 08:30 New York time moves that day's S&P 500 close and the next Nifty close; the Fed's 14:00 decision moves the next Nifty session); the morning brief goes out once a trading day in the hour before the open, marks events already out and says when the options desk is waiting; option alerts come only for the desk's expiries and carry its backtest record; `check` warns when the hand-kept dates run short.
* **Live data:**
  * parsers checked against canned Yahoo, NSE and Upstox payloads;
  * one cached series serves every period, refreshes fetch only new bars, and a dividend re-adjustment forces a full download;
  * failures and rate limits serve the last good data, pause requests and back off; the disk cache survives a restart;
  * streamed quotes are decoded and used when fresh; the Upstox chain falls back to NSE;
  * `check` reports every source and gives the fix for each failure (for example the Upstox token when NSE is blocked).
* **Engine and API:**
  * prediction-log scoring and the compute queue's priorities;
  * paper trades close at the target, the stop (when a day touches both) or the time limit, net of costs, against the index;
  * option paper trades open once per day and expiry, after 10:00, only for expiries 1–2 sessions out and only with positive EV after slippage, and settle at the expiry-day close;
  * a full refresh of both markets, then every API route;
  * every forecast point falls inside its own exchange's sessions;
  * with a password set, every route except the health check needs the login.
