# QuantScreener

Real-time index forecasts, options analytics (India) and equity research for the **Indian (NSE)** and **US (NYSE / Nasdaq)** markets, in one self-hosted app. A switch in the dashboard header moves between the two markets.

| | India (NSE) | US (NYSE / Nasdaq) |
|---|---|---|
| Index forecast | **Nifty 50**: rest of today on 5-minute bars, next 10 sessions | **S&P 500**: the same |
| Options desk | Nifty weekly options: chain, PCR, max pain, EV-ranked strategies | not covered: US is equities only |
| Stocks | about 300 companies (Nifty 100, Midcap 100, Smallcap 100) with a tested ranking, daily picks and a model portfolio | 86 large caps with facts and likely ranges; no buy label, because no ranking we tested worked there |
| Market context | Bank Nifty, India VIX, global cues, FII/DII flows | Nasdaq, Dow, Russell 2000, VIX, index futures, yields, dollar, crude |
| News | 9 Indian financial feeds, plus every company's filings with NSE | 10 US feeds (CNBC, MarketWatch, WSJ, Yahoo Finance, Seeking Alpha…) |
| Session | 09:15–15:30 IST and the closing auction to 15:40, NSE holidays | 09:30–16:00 ET, NYSE holidays, 13:00 half-days, daylight saving |
| Costs in backtests | 0.25% round trip | 0.10% round trip |

* **Index forecast, refreshed every 5 minutes.** A live chart shows the rest of today on 5-minute bars and the next 10 sessions, each with a median path and 50% / 90% probability bands. Headline numbers: **today's close, tomorrow's close, next week**, each with P(up). While the market is shut it also says where the next session is likely to **open** and what is left of the move after that, because almost all of what it knows about tomorrow is in the opening price ([below](#validated-on-real-data)).
* **Options desk (India).** The live NSE option chain gives PCR, max pain, OI support and resistance, ATM IV and the implied move. Nine strategies are then ranked by **expected P&L per lot** under our range for expiry day, priced with live premiums. The desk takes no view on direction: it places the range where the option prices themselves put the Nifty and asks only whether they expect too much movement or too little. The ranking is backtested on **every real NSE closing option price since July 2024** (the exchange's daily F&O files). The paper desk trades only expiries 1–2 sessions away, the way you trade. **It has not shown an edge** ([the record](#validated-on-real-data)): use it to see whether options are dear or cheap, not as a reason to trade.
* **Scheduled events.** RBI and Fed rate decisions, US inflation (CPI) and jobs reports, and India's Union Budget, from the official calendars. The forecast tiles and the daily path flag the sessions they land in, and the options desk lists those before expiry: option prices include them, the forecast's range does not.
* **A ranking of Indian stocks that was tested before it was published.** Every stock gets a rank from 0 to 100: half momentum (its rise over 6 and 12 months, its place against the 200-day average), half steadiness (that rise for the risk taken, nearness to the 52-week high, low volatility). The label on top of it (Buy list, Wait, Hold, Neutral, Avoid, and Good results for a company whose results the market just liked) comes with what such stocks went on to do on NSE's own price files from 2016 to 2026, delisted companies included: how many made money, how they did against the average stock, and how far that could be luck ([the study](#the-stock-ranking-tested-on-every-company-there-was)). Next to it: the likely range for one and three months, results dates, fair value, and other forecasts. Click a stock for its chart, news and filings, and fundamentals.
* **Compared with other forecasts.** Next to each forecast sit the market's own forecasts of the same closes, for Nifty 50, Bank Nifty and Sensex, and for the S&P 500 and Nasdaq 100. The options market's range comes from at-the-money implied volatility (NSE) or the volatility index (India VIX, VIX1D, VIX, VXN). For the S&P 500 and Nasdaq-100 next close, there are also the Kalshi crowd's odds from its regulated daily range markets. A random walk sets the floor. Every source is logged and scored on the actual close, only on closes we also forecast, so you can see whether we beat the market's own forecast. The screener adds the same comparison for stocks on the right: the 10-session range each stock's options price (NSE's daily F&O file for India, Yahoo option chains for the US) and Wall Street's consensus target and rating. Daily snapshots are scored after 10 sessions: rank correlation with the actual returns, ours vs the Street's, and range coverage, ours vs the options market's.
* **Indian large, mid and small caps.** The India list covers the Nifty 100 (large caps), Nifty Midcap 100 and Nifty Smallcap 100, about 300 companies, downloaded from NSE's own index files and cached for a week, so index changes flow in by themselves. Pick other cuts with `UNIVERSE`, e.g. `large:nifty100,mid:midcap150,small:smallcap250` for the whole Nifty 500, or `nifty50` for the old list.
* **Swing trades.** Dips in strong stocks: rank above 80 after a few sharp down days (RSI(2) under 10), bought at the next open and sold at the first close above the 10-day average, after 10 sessions at the latest. In 18,251 such trades since 2016, 65% won but the average was only +0.19% after costs, and the tab says so: it is for timing a purchase you want anyway. The first version fitted buy and sell levels to each stock's own past year; it showed 58% winners and won 31-37% on years it had not seen. `/api/swing?market=IN`.
* **Daily picks (India).** Each trading day, in the hour before the open, the best of the buy list is written down, pushed as an alert and never edited: up to 3 large, 3 mid and 3 small caps, no more than 2 from one industry, none with a caution against it (an unexplained fall, lasting damage in the news, NSE surveillance). There is no target and no stop. There is no need to hurry at the bell either: on the day they were bought such stocks slipped 0.36% on average between the open and the close. A pick is followed until the rule sells it, and it counts once however many days it stays on the list. Below it: the weakest stocks of the ranking, and high-ranked stocks that were left out with the reason. `/api/picks?market=IN`.
* **Model portfolio (India).** A paper portfolio run by the rule that was tested, 20 stocks in equal amounts. Once a week, after the last close, whatever ranks under 70 is sold and the gaps are filled from the top of the ranking, at most 3 from one industry (so it also buys some stocks just below the buy list). The orders are stored and pushed before the open they trade at, so the record can't be written with hindsight. The tab shows the trades, the holdings, the live record next to the Nifty 50 and Nifty 500, the same rule on past prices, and what happens when you hold two stocks instead of twenty. A calculator turns an amount into shares; what you type stays in your browser. `/api/portfolio`.
* **Follow-up, and a stock you own.** Every signal stays in view until it is sold and for six weeks after: what to do now (sell, don't add, keep), and its move split into the market's part, its industry's part and its own, with what was reported on its biggest days and the latest news and filings. *Check a stock you own* does the same for any stock and price you type in, and says where it ranks and what the tested rule would do with it. It also names the days that did most of the move, each next to the market and to the stock's own kind (state-run and private banks are kept apart: they often part ways), with the headlines and filings of those days, or says that none gave a reason. That happens in your browser; nothing you type is sent or saved. `/api/followup?market=`.
* **Why did it move?** Headlines are matched to companies by the names papers use, with sister companies and brokers' opinions told apart (SBI Life is not SBI), and to whole sectors ("PSU banks fall" reaches every state-run bank). Every company's filings with NSE (results, orders, penalties, resignations) are read. When a stock, a sector or the index moved and nothing stored says why, the app **searches Google News for that company and that day** and keeps the few headlines that give a reason, or says that it found none. A reason is a newsroom's report of an event, or a headline that states the move and its cause and whose percentage fits that day; pages generated for search engines ("share price target 2030") are left out everywhere. Clearly bad news keeps a stock off the daily picks (a sector's, when the headline says what caused it: that the shares fell is in the price already), but only what happened that day counts: "down 13% for the year" is no news. This works without an AI key.
* **Refreshes every 10 minutes.** GitHub's own schedule is best effort and fired the deploy only 1-3 times a day, so `ticker.yml` stays awake through each session and starts a refresh every 10 minutes itself. If refreshes stop, the ranking falls three sessions behind or an AI provider runs out of credit, a notice at the top of the page says so, and no picks are made from an old ranking.
* **Costs tab.** What the product spends, month to date and projected: every AI call priced and logged by provider, task and day, plus GitHub Actions minutes, any fixed costs (`COST_FIXED_MONTHLY`, e.g. `VPS:6`) and the free services, in dollars and rupees. AI spend is capped at $1 a day and $20 a month by default (`LLM_DAILY_BUDGET_USD`, `LLM_MONTHLY_BUDGET_USD`). The caps are counted in the database, so restarts (every run on GitHub Actions) can't reset them. Within the day's budget the brief may use 45% and the fair-value checks 25%, so there is always some left to read headlines, the cheapest and most useful task.
* **Fair value, for information.** Two independent views, blended: the analysts' target discounted by a year's required return, and peers (book value against return on equity for banks and lenders, forward P/E of the same industry for the rest). Each value carries a confidence, and none is shown as upside when its inputs contradict each other. It is not part of the rank, because there is no free record of what companies' figures looked like in the past to test it on. A stock that moves far more than its beta and usual volatility explain is investigated when an AI key is set and in credit: Grok (live web and X search) or Claude (web search) classifies the cause as structural, temporary or noise and adjusts the value. Until then an unexplained fall keeps the stock off the daily picks. When a provider runs out of credit the dashboard says so, and it is retried once in a while instead of on every call.
* **News engine.** Each market's feeds are scored for sentiment and impact and matched to stocks (US matching also understands `$TICKER` and `NASDAQ:TICKER`). With an xAI key, Grok scores headlines and writes one market brief a session, before the open, from live web and X search; the page shows when it was written and drops it once it is old. Without one a word list does the scoring. It can tell plain good or bad news about a company, not what matters to a market, so only headlines an AI has read may nudge the index forecast or raise a market-wide alert.
* **Push alerts.** A **morning brief** for each market in the hour before the open: today's likely range, the overnight moves, FII/DII flows, the day's scheduled events, the options desk's pick (or why it is waiting) and the top of the ranking. Then the day's new picks, the model portfolio's weekly trades, **when it is time to sell a stock that was signalled**, dips in strong stocks, big forecast moves for the Nifty or the S&P 500, Nifty option ideas (only once the desk's backtest shows an edge, which it does not today) and news: what an AI reads as high-impact for the market, and plain good or bad news about a stock the app has signalled, picked or holds in the model portfolio, once a day for each story. They are listed on the Alerts tab and, once you [set up a channel](#getting-alerts-on-your-phone-2-minutes), go to your phone (ntfy or Telegram), email or a webhook. Each names its market.
* **Backtests and a live track record.** Walk-forward backtests for every index model, the options desk on real NSE option prices since July 2024, and the stock ranking on every NSE company since 2012, including the ideas that failed. Each label's live results are shown next to its tested ones. Every forecast the app makes is logged and scored against what actually happened. Two paper-trading ledgers show whether the advice makes money:
  * every stock that joins the buy list is bought at the next open and sold when a weekly review finds it outside the top 30%, net of costs, against the index;
  * the options desk's top Nifty strategy is entered once a day while the weekly expiry is 1–2 sessions away (after 10:00 IST, only if its expected value survives slippage), held to expiry and settled at the level NSE uses, net of costs.

> **Read this first.** No software predicts markets precisely, and anything claiming otherwise is selling something. This app produces *calibrated probabilities*: when it says "90% band", about 90% of outcomes should land inside. Each model is validated on held-out data, and its directional view is **shrunk toward zero** unless it has shown real out-of-sample skill. When there is no edge, the dashboard says so ("edge used 0%") rather than inventing a direction. Use the backtest and track-record tabs to judge how much to trust it. This is research tooling, not investment advice; it is not a SEBI- or SEC-registered adviser.

## Quick start

```bash
pip install -r requirements.txt
cp .env.example .env          # optional: add API keys / notification settings
python -m quantscreener serve # open http://localhost:8000
```

The first run downloads about five years of history for the indices and every stock on both lists, and three years of NSE's daily price files for the ranking, then trains the models. Expect ten minutes or more; the first market in `MARKETS` (India by default) is ready first. After that each market refreshes every 5 minutes during its own trading hours and every 30 minutes outside them.

To run it for your phone, on your laptop or on an always-on server, see [Deploy](#deploy).

### Choosing markets

| Setting | Default | Meaning |
|---|---|---|
| `MARKETS` | `IN,US` | Markets to run, in dashboard order. `IN` or `US` alone runs one. |
| `UNIVERSE` | `segments` | India: Nifty 100, Midcap 100 and Smallcap 100; or your own cut of NSE indices, `nifty50`, or a list of NSE symbols (`RELIANCE,TCS,INFY`). |
| `NSE_HISTORY_DIR` | in the cache folder | Where NSE's daily price files (three years, about 780 of them) are kept for the ranking. |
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
python -m quantscreener options-backtest  # the Nifty options desk on real NSE closing option prices since July 2024
python -m quantscreener report TCS        # analyst report; the market comes from the symbol
python -m quantscreener snapshot site     # one refresh, then the dashboard as a static website in ./site
python -m quantscreener report NVDA
python -m quantscreener validate          # the daily model on real S&P 500 / NASDAQ history (offline, ~4 min)
python -m quantscreener validate --live   # the same on live Nifty 50 and S&P 500 history, plus the intraday model
python -m pytest                          # test suite (runs offline)
```

### API

Every data route takes `?market=IN` or `?market=US` (default: the first market): `/api/forecast`, `/api/market` (cues and flows), `/api/screener`, `/api/news`, `/api/backtests`, `/api/track-record`, `/api/picks`, `/api/portfolio`, `/api/followup`, `/api/swing`, `/api/evidence` (the study behind the labels), `/api/signals` (paper trades of the signals), `/api/benchmarks` (other forecasts of the same closes and how each scored), `/api/costs` (spend), `/api/status` and `POST /api/refresh`. `/api/options` and `/api/option-trades` (paper trades of the top option strategy) are India only. `/api/stock/{symbol}` and `POST /api/stock/{symbol}/report` work out the market from the symbol. `/api/markets` lists the markets, `/api/alerts` returns alerts from all of them, and `/api/stream` pushes server-sent events when a market updates. `/api/nifty/forecast` remains as an alias for the India forecast.

## API keys and data sources

| What | Key needed? | Used for |
|---|---|---|
| Yahoo Finance (via `yfinance`) | no | prices for both markets (daily + 5-min, delayed), fundamentals, results dates, global cues |
| NSE daily files | no | the ranking: prices of every listed stock, corporate actions, results dates, surveillance lists, company filings |
| Yahoo Finance streaming | no | real-time quotes for the indices and cues, with no polling (falls back to polling when blocked) |
| NSE website | no | Nifty option chain, FII/DII flows (works from home connections; NSE blocks most cloud servers) |
| **Upstox Analytics Token** (`UPSTOX_ANALYTICS_TOKEN`) | optional, free | Nifty option chain with Greeks on servers that NSE blocks (see [Deploy](#deploy)) |
| RSS, India: ET, Moneycontrol, Mint, Business Standard, NDTV Profit, Google News | no | Indian news |
| RSS, US: CNBC, MarketWatch, WSJ Markets, Yahoo Finance, Seeking Alpha, Investing.com, Google News | no | US news |
| **xAI Grok** (`XAI_API_KEY`) | optional | headline scoring, live market brief (web + X search), analyst reports |
| Anthropic Claude (`ANTHROPIC_API_KEY`) | optional | deeper analyst reports (preferred over Grok for reports when both are set) |
| ntfy / Telegram / SMTP / webhook | optional | push notifications |

**Free data, kept usable on a server.** Yahoo publishes no limits and slows down busy IP addresses, cloud servers most. So every Yahoo request goes through one throttle (`YAHOO_REQUESTS_PER_SECOND`, default 2), which pauses for 30 seconds to 15 minutes after a "too many requests" answer. Each price series is kept once, on disk, at the longest history any part of the app asked for. Refreshes download only the last few bars and merge them; a full download runs weekly, or at once when a dividend or split re-adjusts the history. When Yahoo fails or is paused, the last good data is served rather than nothing. When it leaves out a recent session, the app keeps its own bar or takes NSE's. The status line at the bottom of the dashboard shows when Yahoo is paused and where the option chain comes from.

**Adding more data later.** Every price source sits behind one small interface (`quantscreener/data/base.py: MarketDataProvider`, Yahoo-style symbols such as `RELIANCE.NS`, `AAPL`, `^NSEI`). For true real-time data, implement it for a broker or data API and select it in `data/__init__.py`. For India that could be Zerodha Kite Connect, Upstox, Dhan or Angel SmartAPI; for the US, Alpaca, Polygon or Interactive Brokers. Everything else (models, options, alerts, dashboard) keeps working.

### Getting alerts on your phone (2 minutes)

1. Install the **ntfy** app (Android/iOS) and subscribe to a hard-to-guess topic, e.g. `qs-7f3k9-alerts`.
2. Put `NTFY_TOPIC=qs-7f3k9-alerts` in `.env` and restart. On GitHub, save it as a repository secret instead ([below](#free-on-github-no-server)).
3. Press **Test alert** in the dashboard. (The published site has no such button; the next alert that is due will arrive.)

Alerts look like this (illustrative numbers):
> **India daily picks for 28 Dec: 2 new**
> Large · ASIANPAINT: rank 96, about ₹2,366, 56 of 100 like it were up after 3 months
> Still on the list: TITAN, CIPLA, CUMMINSIND. Buy at the open or later in the day; sell when a weekly review finds the stock under rank 70. No target and no stop: neither helped in the tests.

The India alerts for picks and portfolio trades come once a day before the open; price-based alerts only while that market is open or in the hour before it opens; news alerts at any time.

The morning brief arrives once a trading day per market, between an hour before the open and half an hour after it (`ALERT_MORNING_BRIEF=false` turns it off); `python -m quantscreener once` prints it at any time, for the next session once the market has closed. Illustrative numbers:
> **Nifty 50 today: 26,100-26,400 likely (50% range)**
> Close: median 26,250 (+0.21%), 90% range 25,900-26,600. P(up) 55%.
> Overnight: Nasdaq −1.6%, S&P 500 −1.2%, Crude oil +0.4%. India VIX 13.4.
> FII −1,235 cr, DII +2,346 cr (03-Dec-2026).
> Events for today's session: RBI policy decision 10:00.
> Options, expiry 2026-12-08 (2 sessions away): on paper Bull put spread comes first, EV ₹400/lot, POP 70%. Backtest (215 trades on real NSE prices): made ₹436 a trade vs ₹833 expected, t +0.8 (below 2: could be luck).
> Top of the ranking: TITAN 100, CIPLA 96.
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

`.github/workflows/deploy.yml` runs the app on GitHub's machines: every 10 minutes while the NSE or the NYSE is open (and in the hour before each opens), a job refreshes both markets, sends the alerts that are due (the morning brief included), and publishes the dashboard at **https://shivasaikuduka28-spec.github.io/quantscreener/**. The first refresh after the NSE close also reruns the backtests. The database (track record, paper trades, alert history) carries over between runs in the Actions cache. NSE's website works from GitHub's machines, so the option chain needs no Upstox token.

One-time setup on GitHub:
1. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
2. For phone alerts, **Settings → Secrets and variables → Actions → New repository secret**: `NTFY_TOPIC` (your ntfy topic). Optional: `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, `XAI_API_KEY` (Grok), `ANTHROPIC_API_KEY`, `UPSTOX_ANALYTICS_TOKEN`.
3. **Actions → Deploy dashboard → Run workflow** for the first build (up to half an hour); after that it runs on its own.

Trade-offs: the site is public (it shows market data only) and has no password; GitHub can start scheduled jobs a few minutes late at busy times; the dashboard's Refresh, Test alert and analyst-report buttons are hidden, and full stock pages exist for about 40 names per market (the top of each segment, the picks and the model portfolio); the others open with what the screener knows. Nothing about your own holdings is on the site: the check for a stock you own runs in your browser. The first run downloads about 780 daily price files from NSE and takes up to half an hour longer. For a private, always-on app with every feature, use a VPS (below).

### On your laptop (Windows, macOS, Linux)

1. Install Python 3.11 or newer (Windows: `winget install Python.Python.3.13`) and Git, then get the code:
   ```bash
   git clone https://github.com/shivasaikuduka28-spec/quantscreener.git
   cd quantscreener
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
data/        nse_equity.py   NSE's daily files as a price history without survivorship bias
             live (Yahoo + NSE + Upstox) and synthetic providers; NSE and NYSE calendars (holidays, half-days, DST)
             cache.py   request throttle and disk cache;  stream.py  Yahoo real-time quotes;  upstox.py  option chain
             events.py  rate decisions, inflation and jobs reports, the Budget: when each lands and which close it moves
universe.py  Nifty 50 and US large-cap lists, index and cue symbols
features.py  technical/vol/VIX/global-cue features (strictly no look-ahead; tested)
models/      forecaster.py   multi-horizon probabilistic forecaster
             index.py        intraday + daily index paths, today/tomorrow/next-week
             gap.py          where the next session is likely to open
             backtest.py     walk-forward evaluation;  validate.py  the same on real index history
options/     analytics.py    Black-Scholes, greeks, IV, PCR, max pain, OI walls, the level the options themselves expect
             strategies.py   EV ranking of strategies under our range
             bhavcopy.py     NSE's daily option files and the level each expiry settled at;  backtest.py  the desk on them
equity/      ranking.py      the tested ranking and its labels;  evidence.json  what each label went on to do
             screener.py     every stock's rank, odds, likely range, fair value and cautions
             valuation.py    fair value: discounted Street target and peers;  review.py  shocks checked against the news
             swing.py        dips in strong stocks
book.py      the model portfolio: the weekly rule (the same function the study tests) and its live record
picks.py     the daily list, frozen before the open;  followup.py  every signal until it is sold, and why it moved
news/        engine.py       RSS ingestion per market, sentiment (lexicon or Grok)
             names.py        which companies a headline names: short names, look-alikes, brokers' opinions
             papers.py       who wrote it: newsrooms, and generated pages
             lookup.py       searches the news for days nothing stored explains
             context.py      headlines by company and sector, and NSE filings, behind a move
llm/         client.py       Grok + Claude clients with rate limiting
alerts.py    alert rules;  notify/channels.py  ntfy/Telegram/email/webhook/browser
engine.py    one refresh loop per market; compute.py the shared model thread
api.py       FastAPI + SSE;  web/  the dashboard;  snapshot.py  the static website
research/    the studies, run on GitHub (research.yml): the ranking, the portfolio and the exits (strategy.py), when to
             place an order (timing.py), what is in the opening price (open.py), how to look past the next session
             (path.py), the options desk and direction (desk.py), the closing auction (close.py), the portfolio after
             tax (tax.py), and a new version tried out on a copy of the hosted app's data (rehearse.py)
```

**Forecasting.** For each horizon (5-minute bars: 1 to a full session ahead, 75 bars on the NSE and 78 on the NYSE; sessions: 1 to 11 ahead) the model predicts the volatility-normalised return. It uses an ensemble of a shallow gradient-boosted tree model and ridge regression. Volatility for the daily models is a GJR-GARCH(1,1) forecast with Student-t errors (from the open-source `arch` package). It captures two things a plain moving average misses: volatility drifts back toward normal after a shock, and it rises more after falls than after rallies. Intraday models use a session-aware volatility model. It learns how much of a day's variance comes in the overnight gap and in each 5-minute slot (busy open and close, quiet midday), so the band to today's close covers only the bars left today and tomorrow's band includes the gap. Either is blended with the market's VIX (India VIX or CBOE VIX), so the bands widen and narrow with the regime. The ensemble's view is shrunk toward zero by a factor chosen on a chronologically later, *purged* validation split. It is then shrunk again in proportion to how many independent validation windows backed that choice, n / (n + 100). A one-session-ahead intraday model has only about 15 such windows in 60 days of bars, so its direction call stays near 50%. The bands come from **split-conformal calibration**: empirical quantiles of the validation residuals, which capture fat tails and skew, with a finite-sample correction that widens the tails when few independent windows back them. Overseas cues (US, Asian and European indices, futures, currencies) enter a forecast only if their session closed before the forecast is made, so nothing from the future leaks in. While the market is open, today's close comes from the intraday model, and later sessions are chained on from it. Only the next session has a view on direction; later ones carry it on and get wider, because a separate view for each did worse in all six comparisons and leaned against big opening gaps (`research/path.py`). News sentiment shifts the 1-day median by at most 0.15σ, a deliberately small prior until enough logged history exists to fit it, and only when an AI has read most of the headlines.

### Validated on real data

Every number here comes from a walk-forward test: each forecast is made by a model trained only on data before it, with a gap as long as the horizon so no training target overlaps the test. Nothing is tuned on the test period. The live-data numbers come from the [Live data check](#tests) run on 25 December 2026; it reruns after every push, and the dashboard's Backtests and Options tabs show the same tests on the running app's own data.

**Daily forecasts, Nifty 50 and S&P 500, December 2018 to December 2026** (`validate --live`, about 2,000 forecasts per row):

| Index | Horizon | 90% band coverage, EWMA → GARCH | 90% band width | Interval score (lower is better) | Brier skill vs a coin flip / vs the period's up-rate |
|---|---|---|---|---|---|
| Nifty 50 | 1 day | 89.9% → 89.9% | 3.03% → 2.94% | 4.33 → 4.17 (−3.7%) | +0.027 / +0.021 |
| Nifty 50 | 2 days | 90.1% → 90.1% | 4.65% → 4.49% | 6.00 → 5.76 (−4.1%) | +0.021 / +0.012 |
| Nifty 50 | 5 days | 89.4% → 89.4% | 7.35% → 7.18% | 10.02 → 9.75 (−2.8%) | +0.014 / +0.001 |
| S&P 500 | 1 day | 89.5% → 89.6% | 3.41% → 3.22% | 4.84 → 4.47 (−7.7%) | +0.021 / +0.013 |
| S&P 500 | 2 days | 89.2% → 89.6% | 4.84% → 4.69% | 6.43 → 6.08 (−5.3%) | +0.029 / −0.003 |
| S&P 500 | 5 days | 91.1% → 89.8% | 7.72% → 7.39% | 10.08 → 9.74 (−3.4%) | +0.022 / −0.023 |

The Brier skill compares the forecast's P(up) with two references. A coin flip (always 50%) is known in advance; the period's up-rate (54-60% of days here) is the usual reference but uses hindsight.

**Is there anything in the direction to trade?** The same forecasts, scored from the last close, as they are quoted, and from the next open, the first price anyone can trade at. "The gap itself" is how often the forecast was on the right side of the opening gap. The last columns trade every call of 55% or more either way from the open to the horizon's close, one position at a time, after costs (`research/open.py`):

| Index | Horizon | Right from the last close | The gap itself | Right from the open | Traded from the open | A trade | t |
|---|---|---|---|---|---|---|---|
| Nifty 50 | 1 day | 54.9% | 64.5% | 47.9% | −65.8% in 1,009 trades | −0.106% | −3.7 |
| Nifty 50 | 2 days | 56.5% | 68.0% | 51.0% | −3.1% in 397 trades | −0.008% | −0.1 |
| Nifty 50 | 5 days | 55.6% | 68.3% | 52.1% | −11.9% in 81 trades | −0.157% | −0.8 |
| S&P 500 | 1 day | 55.5% | 61.1% | 52.7% | +16.7% in 892 trades | +0.017% | +0.5 |
| S&P 500 | 2 days | 58.4% | 60.3% | 55.0% | +89.0% in 437 trades | +0.146% | +1.9 |
| S&P 500 | 5 days | 59.1% | 59.8% | 57.9% | +9.9% in 119 trades | +0.079% | +0.4 |

**Intraday forecasts, the last six weeks of 5-minute bars** (all Yahoo keeps), EWMA → the session-aware model the app uses:

| Index | Forecast | 90% band coverage | 90% band width | Interval score |
|---|---|---|---|---|
| Nifty 50 | next hour (12 bars) | 92.8% → 91.0% | 1.23% → 1.02% | 1.54 → 1.21 (−21.8%) |
| Nifty 50 | one session ahead (75 bars) | 99.6% → 99.6% | 3.93% → 3.86% | 3.95 → 3.87 (−1.9%) |
| Nifty 50 | today's close, from every bar | 97.0% → 91.3% | 2.48% → 1.53% | 2.57 → 1.79 (−30.4%) |
| S&P 500 | next hour (12 bars) | 91.7% → 90.5% | 1.73% → 1.49% | 2.55 → 2.11 (−16.9%) |
| S&P 500 | one session ahead (78 bars) | 95.4% → 94.6% | 7.49% → 7.44% | 7.96 → 8.02 (+0.8%) |
| S&P 500 | today's close, from every bar | 97.9% → 95.6% | 4.63% → 3.03% | 4.70 → 3.20 (−32.1%) |

Intraday P(up) scored between −0.016 and +0.016 against a coin flip: no direction skill, so the app keeps it near 50%.

**The options desk on real NSE closing option prices, 8 July 2024 to 21 December 2026** (`options-backtest`; 604 days and 129 expiries, each settled at the level in NSE's own file; P&L per one-lot position after slippage and ₹60 a leg; return on the capital at risk; the two rows with a view come from `research/desk.py`):

| Rule | Trades | Win rate | Total P&L | Return on risk | t |
|---|---|---|---|---|---|
| **The desk: our range against the options', no view on direction, expiry 1-2 sessions away** | 215 | 47.0% | +₹93,687 | +5.3% | +0.8 |
| … entered 1 session before expiry | 102 | 48.0% | +₹451 | 0.0% | 0.0 |
| … entered 2 sessions before expiry | 113 | 46.0% | +₹93,236 | +11.4% | +1.0 |
| … entered 3-5 sessions before expiry (not traded) | 262 | 43.5% | +₹71,566 | +3.9% | +0.4 |
| … expiries in 2024 / 2025 / 2026 | 29 / 98 / 88 | 45% / 44% / 51% | +₹16,138 / +₹76,366 / +₹1,182 | +17.5% / +10.2% / +0.1% | 0.9 / 0.8 / 0.0 |
| With the forecast's view on direction (the desk until December 2026) | 238 | 47.9% | +₹150,836 | +9.6% | +1.3 |
| With the range's middle at the index plus interest | 241 | 53.1% | +₹232,360 | +14.5% | +1.9 |
| Always a bear put spread | 604 | 43.5% | +₹263,147 | +10.6% | +1.2 |
| Always an iron condor | 597 | 77.1% | −₹65,389 | −1.1% | −0.4 |
| Always an ATM straddle, bought | 604 | 37.3% | −₹1,136,567 | −11.4% | −2.2 |
| Always a bull call spread | 604 | 35.9% | −₹598,057 | −19.4% | −2.5 |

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
* **GARCH makes the daily ranges sharper** in all twelve daily comparisons, which is why it is the default (`DAILY_VOL_MODEL=garch`). The **session-aware intraday model** cut the interval score by 16-32% for the next hour and today's close in both markets, and is the default (`INTRADAY_VOL_MODEL=session:1`).
* **The direction call is the opening gap, and nobody can trade it.** The Nifty's next-day P(up) beats both references, but only when it is measured from the last close, where it was right 54.9% of the time. New York's evening is in India's opening price before anyone here can act on it: the gap itself went our way 64.5% of the time, from the open to the close the call was right 47.9% of the time, and trading it from the open would have lost 66%. In the S&P 500 a little is left after the open (52.7%, t +0.5), which could be luck. So the page shows the likely open next to the forecast, and what is left after it. Two and five days out, and during the day, P(up) adds little beyond knowing that markets rise slightly more often than they fall. Use the ranges.
* **No options rule has proved an edge.** The desk made ₹436 a trade where it expected ₹833, and nothing at all in 2026. A rerun on the same day gave 217 trades and +3.2% (t 0.5), because the models had been refitted on freshly downloaded overseas prices and a few close calls in the ranking fell the other way: that is how little such a figure means. Its earlier versions looked better, but part of that was a bet on direction: the options often trade as if the Nifty stood 15 points higher or lower than the index plus interest, so a range placed at the index bought puts whenever they stood higher (126 bearish trades against 45 bullish ones). We had decided before seeing the result that a bet nobody chose is not an edge, so the desk now has none. An options idea goes to your phone only if the record reaches a t of 2 (`ALERT_OPTIONS_MIN_T`). What the prices do show: **buying options lost money**. A straddle bought every day lost ₹1,882 a lot on average.

### The stock ranking, tested on every company there was

`research/strategy.py`, run on GitHub on NSE's own daily files from 2012 to 24 December 2026: at every date the 300 most traded companies of that day, 860 in all, those that later collapsed, merged or were delisted included. Ranked on a close, bought at the next open, 0.25% a round trip. Rules were chosen on the years to 2023; 2024-26 was kept aside to confirm or reject them (and has been looked at more than once since, so treat it as a weak confirmation).

**What stocks with each label went on to do, 2016-2026.** Made money / lead over the average stock in the same weeks (t-statistic; under 2 can be luck):

| Label | after 1 month | after 3 months | 3-month lead, 2016-19 / 2020-23 / 2024-26 |
|---|---|---|---|
| Buy list | 55% / +0.9% (+4.1) | 60% / +2.2% (+3.9) | +2.5% / +3.0% / +0.7% |
| Good results | 58% / +1.3% (+2.8) | 63% / +2.8% (+3.6) | +3.5% / +2.6% / +2.1% |
| Wait | 52% / +0.2% (+0.6) | 55% / +0.5% (+1.4) | +3.1% / −1.5% / 0.0% |
| Hold | 53% / +0.5% (+3.4) | 58% / +1.4% (+3.5) | +2.2% / +0.9% / +0.9% |
| Neutral | 52% / 0.0% (+0.4) | 55% / +0.1% (+1.1) | +0.4% / −0.1% / +0.1% |
| Avoid | 49% / −0.6% (−3.8) | 51% / −1.8% (−3.9) | −2.8% / −1.3% / −0.9% |
| **The 100 most traded companies only:** | | | |
| Buy list | 53% / +0.1% (+0.4) | 56% / +0.2% (−0.1) | +1.2% / −0.1% / −0.8% |
| Wait | 48% / −0.2% (−0.2) | 53% / +0.1% (+1.1) | +3.9% / −2.4% / −1.1% |
| Hold | 55% / +0.2% (+1.2) | 58% / +0.2% (+0.3) | +1.3% / −0.7% / 0.0% |
| Neutral | 52% / −0.1% (−1.1) | 56% / −0.5% (−1.4) | +0.4% / −1.6% / +0.1% |
| Avoid | 51% / −0.5% (−2.6) | 53% / −1.7% (−3.0) | −2.8% / −1.0% / −0.9% |

**The model portfolio's rule** (20 stocks, at most 3 from an industry, reviewed weekly, sold under rank 70), after costs; the indices with dividends:

| | a year, 2016-26 | 2016-19 / 2020-23 / 2024-26 | Worst fall | Volatility |
|---|---|---|---|---|
| The rule | 28.9% | 14.2% / 51.8% / 21.5% | −29% | 20% |
| The same, only among the 100 most traded | | 7.4% / 26.4% / 8.9% | −35% | |
| Nifty 500 | 13.9% | 12.1% / 20.1% / 8.3% | −38% | 16% |
| Nifty 50 | 12.9% | 13.5% / 17.2% / 6.6% | −38% | 16% |
| Average stock | 14.5% | 4.5% / 28.2% / 10.9% | −54% | 19% |

It made 447 trades, held for 95 sessions at the median; 54% made money, 44% on average against 12% lost on the others.

**After tax** (`research/tax.py`): India takes 20% of the gain on shares sold within a year and 12.5% later on, plus a 4% cess. The rule sells most stocks within a year and pays every March; an index fund held to the end pays once.

| Started, and sold at the end of | The rule, before tax | After tax | After tax, with costs twice as high | Nifty 500 fund, after tax |
|---|---|---|---|---|
| 2016-26 | 28.9% | 25.5% | 24.7% | 12.8% |
| 2016-19 | 14.2% | 12.2% | 11.8% | 10.7% |
| 2020-23 | 49.9% | 43.1% | 42.5% | 17.7% |
| 2024-26 | 21.2% | 18.1% | 17.5% | 7.3% |

What this shows:
* **The ranking moves the odds a little.** It doesn't tell you what one stock will do: 4 in 10 stocks on the buy list still lost money over three months.
* **Its surest part is the bottom.** The lowest 30% lagged in all three periods. The top led clearly until 2023; its lead since is smaller and could be luck.
* **It says next to nothing about the biggest companies.** Among the 100 most traded, where the large banks, Reliance and TCS are, the buy list did no better than the average. Only the "Avoid" end lagged there too.
* **Much of the portfolio's gain came from 2020-23,** when small and mid caps soared. In 2025 it lost 6.4% while the Nifty 500 gained 8.1%. Ahead of the index by 12% a year in 2024-26, but with a t-statistic of 1.5: too short a time to rule out luck. A fall of 30% has happened and should be expected again.
* **A couple of stocks is not a portfolio.** Held for three months, one stock from the buy list beat the Nifty 500 51% of the time and two 53%, close to a coin toss; one in six single stocks lost over 10%.

**What was tried and dropped.** A target and a stop a few percent away, out after 10 sessions, was this app's plan until December 2026: it made between −0.2% and +0.1% a trade over 13 years, whichever stocks it was used on. Waiting for a lower price earned 0.7% a signal against 1.7% for buying at the next open. Trading at the close instead of the open made no difference (29.0% a year buying at the close, 28.9% at the open). Models fitted to past prices did worse than the plain ranking in two periods of three. Tighter stop-losses traded more and made less in two periods of three. Leaving the market when it is weak didn't help: the average stock did as well after a weak market as after a strong one. On the 86 US companies the same ranking's top 10 lagged the list, so US stocks get no buy label.

**A mistake worth knowing about.** The first run of this study said fitted models were brilliant. One of their inputs was blank for companies that later shrank or disappeared, which told the model in advance who would fail. All results that used it were thrown away (`HINDSIGHT` in `research/edge.py`). If a backtest looks too good, look for this first.

### Notes on the methods

**Scheduled events.** Each event is stored at the moment its news lands, in its own time zone, and moves the first close after that moment in each market. A US report at 08:30 New York time moves that day's S&P 500 close and the next Nifty close, because the NSE has already shut; a Fed decision at 14:00 New York time lands at 00:30 IST, before the next Nifty session. The Nifty answers to the Fed and US data as well as the RBI and the Budget; the S&P 500 only to US events. The forecast does not model the events: its bands come from ordinary days, so on an event day the real range can be wider. Option prices do include them (implied volatility rises before a big announcement), which is why the options desk names the events before expiry: a forecast range narrower than the implied one is expected then, not an edge. The dates come from the Fed's FOMC calendar, the BLS release schedule and the RBI's MPC schedule, and need a yearly update in `quantscreener/data/events.py`. `check` warns three weeks before a list runs out.

**Options (India).** Our range for expiry day is moved so that it averages the level the option prices themselves put the Nifty at (put-call parity over the seven strikes nearest the money). Strategy payoffs are then integrated over it using live chain premiums and costs. If the range is also as wide as the options', every strategy comes out at ≈₹0; the test suite checks this to within 1% of premium. A positive EV therefore means one thing: the options price in more movement, or less, than we expect. It does not mean we are right: the backtest above can't tell the desk's profit from luck. Options that expire settle on the average of the Nifty from 15:00 to 15:30 (since 7 December 2026), not on the official close, which the closing auction sets afterwards; the paper trades and the backtest use the level in NSE's own file.

**Options backtest on real prices.** NSE publishes every F&O contract's closing price each day (the UDiFF bhavcopy, since July 2024). `python -m quantscreener options-backtest` downloads all of them (1–2 MB a day, cached) and replays the desk. Each day a model trained only on data up to that close ranks the strategies for the next weekly expiry against that day's real closing premiums. The top pick is held to expiry and settled at the level NSE settled that expiry at, after slippage and costs. Every strategy is also settled every day, so the desk can be compared with simply trading one strategy. The t-statistics count expiries, not trades, because positions that settle on the same expiry share one outcome. The app reruns it once a day and shows it on the Options tab.

**Ranking (`equity/ranking.py`).** Two groups of published signals, each signal turned into a percentile and averaged, with nothing fitted: momentum (12-1 and 6-1 month return, distance from the 200-day average) and steady strength (return for the risk taken, nearness to the 52-week high, low volatility, no lottery-like jumps). It is recomputed after every session from NSE's daily files, so splits, demergers and renamed companies are handled as in the study; when the files can't be had, the app's own prices are used and the page names the source. "Wait" holds back a top stock that has just fallen heavily, or whose last results the market disliked, until its next results. The likely ranges scale the spread of outcomes measured for the label to the stock's own volatility.

**Fair value (`equity/valuation.py`, `equity/review.py`).** The analysts' mean target is a price 12 months out, so it is discounted by a year's required return. Lenders are valued on book value against return on equity, state-run banks below private ones; other companies on the median forward P/E of their industry. The blend is marked unreliable when an input is distorted (a split, a one-off profit) or the views contradict each other. A shock is a residual return against the index of at least 3.5 standard deviations over one day or five, and at least 5% in excess; on pure noise this flags about 1% of stocks. With an AI key, shocks and the top picks are reviewed against current news, up to 4 per refresh (`VALUATION_REVIEWS_PER_CYCLE`), and the value becomes base × (1 + intrinsic-value change × confidence).

**Other forecasts (`benchmarks.py`).** For each index, ours and every other source forecast the same closes: the next one and the one 5 sessions out. Option and volatility-index ranges are lognormal around today's level, with the implied volatility scaled by the sessions of variance left (part of today plus each full session). They are risk-neutral, so they usually run a little wide and say nothing about direction, so they get no P(up). Kalshi's buckets are turned into a distribution: each bucket's bid/ask midpoint is normalised, the CDF is linear inside each bucket and the open tails are one bucket wide. Bank Nifty, Sensex and the Nasdaq 100 have no full forecaster, so their own forecast is the stock-page model: price history and the volatility index. Sensex has no NSE options, so its options column uses India VIX. The scorecard compares sources only on closes forecast within the same hour, by 50%/90% coverage, the quantile (pinball) loss and, where there is a P(up), the Brier score. Stock snapshots overlap from day to day, so their t-statistics count one independent window per 10 days, and none is given before there are three.

**One model thread.** scikit-learn's gradient boosting uses OpenMP, and every Python thread that trains a model gets its own OpenMP worker team. With two markets refreshing, stock pages and backtests, those teams would outnumber the CPUs and every fit would run about 4× slower. So all model fitting goes through one compute thread (`compute.py`), and network I/O stays on each market's own thread. Stock pages go first, then refreshes (the default market first), then backtests, which pause between steps to let urgent work through.

## Honest limitations

* Yahoo's free data can lag by a minute or so, and Yahoo slows down busy IP addresses. The app throttles, caches and serves stale data rather than failing, but for serious intraday use in either market plug in a broker or data feed (above). NSE's website blocks most cloud servers; use the Upstox token there.
* Real-data validation covers December 2018 to December 2026 for the daily Nifty 50 and S&P 500 forecasts, but only the last six weeks or so for the intraday models (Yahoo keeps 60 days of 5-minute bars), and two and a half years for the options desk (NSE's daily option files in this format start in July 2024). That is still too few weekly expiries to prove an edge either way; the t-statistics say how far to trust each line.
* The ranking was tested on every company NSE's files contain, but the live list is today's index members. About 250 of its 300 stocks are among the 300 most traded, which is what was tested; the rest are smaller and less traded, and nothing was measured for them.
* The news and surveillance cautions, and fair value, are judgement: there is no free history to test them on.
* Fundamentals from Yahoo are current snapshots, so value and quality can't be backtested without look-ahead bias. They are shown and not used in the rank.
* The US screener covers 86 large caps, not the whole S&P 500, to keep refreshes quick and the free data sources unthrottled. Set `US_UNIVERSE` to your own list.
* US options are deliberately not covered as trades. US stock option prices are only read for their implied range.
* The comparison uses free, open sources only. Paid ratings (Zacks, TipRanks, Trendlyne and the like) are not scraped: their terms forbid it. Kalshi covers the S&P 500 and Nasdaq-100 next close only, and its data may be unavailable from some networks. India has no equivalent regulated crowd market.
* NYSE holidays and half-days come from the exchange's rules, so they need no upkeep unless the exchange adds a special closure (add it to `NYSE_SPECIAL_CLOSURES` in `data/base.py`). NSE holidays and the Nifty lot size change every year: update `NSE_HOLIDAYS` and `NIFTY_LOT_SIZE` (in `.env`) from NSE circulars. NSE's holidays are entered to the end of 2027 (circular NSE/CMTR/78111); the next list usually comes in mid-December, and `check` warns when it is due.
* The scheduled events are typed in from the official calendars: Fed decisions to January 2028, US inflation and jobs reports to December 2027, RBI decisions to February 2027 (the RBI publishes its 2027-28 schedule around the end of March) and the 2027 Budget. The forecast does not model them; it only flags them.
* The app **does not place orders**. Automated execution needs broker integration, risk limits and human sign-off. Build it only after the live track record has earned it.

## Tests

GitHub Actions runs them on every push (`.github/workflows/tests.yml`). A second workflow, **Live data check** (`.github/workflows/live-check.yml`), runs the whole app against live market data on a GitHub runner: `check`, `validate --live`, a refresh cycle, the backtests, the options backtest on NSE's option files and every API route. It runs after every push and attaches the results to the commit as a check run called "Live data report" (the commit's checks on GitHub). Start it by hand from the Actions tab with "Run workflow".

`python -m pytest` runs 384 tests in one to three minutes, without ever reaching the network. They cover:
* **Options:** put-call parity, IV round-trips and greeks, exact breakevens, and that a fairly priced chain shows no free lunch; the desk's ranking doesn't change with a forecast of a rise or a fall, or when the options stand above the index.
* **Models:** features have no look-ahead, overseas cues included; a random walk gets no fake edge, with about 90% band coverage; a planted signal is found; the small-sample correction widens tails backed by few independent windows.
* **Intraday volatility:** the session model learns a planted overnight share and the intraday U-shape; the band to today's close leaves out the overnight gap and tomorrow's includes it; the walk-forward today-close test scores exactly the path the dashboard draws.
* **Options backtest:** NSE's UDiFF files are parsed, cached once and holidays remembered; on Black-Scholes-priced chains, picks settle at the level in NSE's file with slippage against us, only expiries 1–2 sessions out are traded, and t-statistics count expiries rather than trades.
* **News-checked fair value:** a planted 12% drop is found and measured against the market while pure noise isn't flagged; LLM answers are bounded; an unexplained drop can't raise the value; a structural review cuts it by impact × confidence; a review of an older shock doesn't count for a new one; reviews are cached, redone on a new shock or after 24 hours, and pushed once.
* **Other forecasts:** Kalshi buckets (cents or dollars) give the crowd's quantiles and P(up), and a thin book is rejected; the sessions left count part of today; implied vols are recovered from NSE closing prices; sources are compared only on shared closes; our own track record stays separate; the stock scorecard finds the source that ranked right.
* **Ranking and labels:** the live ranking gives the same ranks as the study's code on the same prices; a heavy fall or badly received results turn a buy into a wait; each label carries the odds measured for it, giants their own.
* **NSE price files:** splits, bonuses, rights, demergers and dividends are checked against the price gap they should have left; renamed companies are joined up; a holiday's repeated file is dropped.
* **Model portfolio, picks and follow-up:** orders are written before the open they trade at and filled at that open; a missed day is caught up; an industry can't take more than its share; picks are frozen once a day; the three parts of a move add up; a big day brings its own news and none that points the other way; an exit is announced once, and while there is still time to sell; a point more in the next day's ranking doesn't take a sell call back; the old target-and-stop signals are followed to the official close of their last day, and a stock the ranking keeps isn't called a sale because such a plan runs out.
* **Fair value and news:** banks are valued on book value and return on equity, contradictory inputs are marked unreliable; sector headlines reach the right companies, bank research notes and tip lists don't count as company news; sister companies, look-alikes, publishers and brokers with an opinion aren't mistaken for the company; a move without a reason is searched for once, or again while the day goes on, and a refused search is retried; adverts for a price target, old results, another period's percentage and another country's banks are not reasons.
* **Index forecast and its backtest:** a model that only foresees the opening gap is right about the close and earns nothing, because trades start at the open; outcomes that overlap are counted once; later sessions carry the next one's view on; a shut market's forecast says where it will open and what is left after that.
* **Closing auction:** finished sessions end at the official close; in the last bar of the day, the forecast for today's close leaves room for the auction and never for the night; forecasts are scored once the official close is out; options settle at NSE's own level, and a trade settled elsewhere is corrected.
* **AI brief, budget and news alerts:** a refused call never re-dates an old brief; no task uses up the day's AI budget alone; the word lists raise no market-wide alerts; a story is told once a day however many versions of it appear, and a sector's day isn't sent as a company's news; adverts, tip lists and repeats of a story are left out; a headline about several companies that went different ways says nothing about any of them.
* **Real data:** on real S&P 500 history (2005-2018 out of sample) the 90% band covers 87-93% of outcomes, and GARCH beats EWMA on the interval score.
* **Calendars:** NYSE holidays, half-days and daylight saving.
* **News:** sentiment directions and ticker matching for both markets; off-topic headlines (films, lifestyle, gadgets) are dropped.
* **Events and alerts:** each event moves the first close after it lands (US data at 08:30 New York time moves that day's S&P 500 close and the next Nifty close; the Fed's 14:00 decision moves the next Nifty session); the morning brief goes out once a trading day in the hour before the open, marks events already out and says when the options desk is waiting; option ideas are pushed only for the desk's expiries and only while its backtest shows an edge; `check` warns when the hand-kept dates run short.
* **Live data:**
  * parsers checked against canned Yahoo, NSE and Upstox payloads;
  * one cached series serves every period, refreshes fetch only new bars, and a dividend re-adjustment forces a full download;
  * failures and rate limits serve the last good data, pause requests and back off; the disk cache survives a restart;
  * a bar Yahoo makes from the morning auction, before the open, isn't taken for a session, and prices from before the open are fetched again after it;
  * a session Yahoo blanks later is kept, on the new price basis after a split; one that is missing altogether comes from NSE's own file, and a signal isn't judged until then;
  * streamed quotes are decoded and used when fresh; the Upstox chain falls back to NSE;
  * `check` reports every source and gives the fix for each failure (for example the Upstox token when NSE is blocked).
* **Engine and API:**
  * prediction-log scoring and the compute queue's priorities;
  * paper trades close at the target, the stop (when a day touches both) or the time limit, net of costs, against the index;
  * option paper trades open once per day and expiry, after 10:00, only for expiries 1–2 sessions out and only with positive EV after slippage, and settle once the expiry's level is known;
  * a full refresh of both markets, then every API route;
  * every forecast point falls inside its own exchange's sessions;
  * with a password set, every route except the health check needs the login.
