"""The engine: one refresh loop per market (India, US), each on its own
exchange-hours schedule, refreshing data, models, options (India only),
screener, news and alerts, and keeping the latest snapshot in memory for the
API and dashboard. Storage, the LLM clients and notification channels are
shared between markets.

Each loop does its network I/O on its own thread and hands model fitting to
the single compute thread (see compute.py), which also serves stock pages and
the daily backtests."""
from __future__ import annotations

import json
import logging
import math
import threading
import time
import traceback
from pathlib import Path
from datetime import date, datetime, timedelta
from datetime import time as dtime

import pandas as pd

from . import alerts as rules
from . import followup
from .compute import BACKGROUND, COMPUTE, INTERACTIVE, REFRESH
from .config import get_settings
from .data import get_provider
from .data import events
from .data.base import to_tz
from .benchmarks import IndexBenchmarks
from .book import Book, log_review, sold_on
from .equity.review import ValuationReviewer
from .equity import swing
from .equity.ranking import RESULTS_HOLD, STALE, Ranker, shown
from .equity.screener import Screener
from .features import daily_features
from .llm.client import LLM
from .markets import Market, get_markets
from .models.forecaster import MultiHorizonForecaster
from .models.index import IndexService
from .news.context import Context
from .news.engine import NewsEngine
from .news.lookup import Lookup
from .notify.channels import Notifier
from .options.analytics import market_forward
from .options.bhavcopy import SETTLES_ON_AVERAGE
from .options.strategies import COST_PER_LEG, rank_strategies
from .picks import DailyPicks
from .storage import RANKED, Store

log = logging.getLogger(__name__)

DISCLAIMER = ("Model output for research and education. Not investment advice; QuantScreener is not a SEBI- or "
              "SEC-registered investment adviser. Forecasts are probabilistic and can be wrong; size positions "
              "accordingly.")


class MarketDesk:
    """Everything for one market: index forecaster, screener, news, options
    (India) and alerts, with its own state snapshot."""

    def __init__(self, m: Market, settings, provider, store: Store, llm: LLM, notifier: Notifier):
        self.m, self.s, self.p = m, settings, provider
        self.cal = m.cal
        self.store, self.llm, self.notifier = store, llm, notifier
        self.news = NewsEngine(settings, llm, store, m, synthetic=settings.synthetic)
        self.index = IndexService(provider, settings, m)
        self.screener = Screener(provider, settings, m)
        self.reviewer = ValuationReviewer(llm, store, self.news, m, settings)
        self.screener.reviews_source = self.reviewer.cached
        self.benchmarks = IndexBenchmarks(self)
        self.picks = DailyPicks(store, m)
        self.screener.implied_source = self._stock_implied_vols
        self.context = Context(self.news, store, m, provider)
        self.lookup = Lookup(self.news, self.context, store, m)
        self.screener.news_source = lambda syms, sectors: self._safe(lambda: self.context.bad_news(syms, sectors, moves=self.screener.moves()))
        # the tested ranking and the paper portfolio run on it: India only (no rule passed the test for the US list)
        nse_files = (settings.nse_history_dir or Path(settings.cache_dir or "data/cache") / "nse_history") if provider.name != "synthetic" else None
        self.ranker = Ranker(store, m, nse_files) if m.id == "IN" else None
        self.book = Book(store, m) if self.ranker else None
        if self.ranker:
            self.screener.rank_source = self.ranker.last
            self.screener.day_source = self.ranker.official
        self._reviews: dict = {}   # the weekly reviews everything bought on the ranking is sold by
        self._exchange: dict = {}  # results dates and surveillance list
        self.screener.events_source = lambda: self._exchange
        self.state: dict = {"status": "starting", "market": m.id}
        self._stock_cache: dict[str, tuple[float, dict]] = {}
        self._last = {"screener": 0.0, "backtest": 0.0, "cycle": 0.0}
        self._cycle_lock = threading.Lock()
        self.priority = REFRESH  # compute-queue priority of this market's refreshes (Engine sorts the default first)

    # ------------------------------------------------------------------ schedule
    def interval(self) -> int:
        # the hour before the open refreshes as often as the session does: the
        # morning brief and the opening forecast should use the latest cues
        return self.s.refresh_seconds if self._active() else self.s.offhours_refresh_seconds

    def due(self) -> bool:
        return time.time() - self._last["cycle"] >= self.interval()

    def _active(self) -> bool:
        """Market open, or within the hour before the open (pre-market planning)."""
        now = self.cal.now()
        if self.cal.is_open(now):
            return True
        if not self.cal.is_trading_day(now.date()):
            return False
        opens = datetime.combine(now.date(), self.cal.open, self.cal.tz)
        return timedelta(0) < opens - now <= timedelta(hours=1)

    def cycle(self) -> dict:
        with self._cycle_lock:
            t0 = time.time()
            self._last["cycle"] = t0
            now = self.cal.now()
            self.state["status"] = "refreshing"
            # network I/O here; fitting and forecasting on the shared compute thread
            news = self.news.refresh()
            inputs = self.index.inputs()
            screen = time.time() - self._last["screener"] > self.s.screener_refresh_seconds or self.screener.last is None
            data = self.screener.load() if screen else None
            ranking = None
            if data:
                self._exchange = (self._safe(self.p.company_events) if hasattr(self.p, "company_events") else None) or self._exchange
                self._safe(self.context.refresh, now)
                if self.ranker:
                    ranking = self._safe(self.ranker.refresh, data[0], now)
                    self._reviews = self._safe(log_review, self.store, self.m, ranking, now) or self._reviews
            # other forecasts' inputs, fetched before the screener builds its rows
            eod_iv = (self._safe(self._eod_ivs) or {}) if self.m.id == "IN" else {}
            if self.m.id == "US":
                self._safe(self._refresh_stock_ivs)
            fc = COMPUTE.run(self._models, news["sentiment"]["tilt"], inputs, data, priority=self.priority)
            # scheduled events over the next sessions, each with the session whose close it moves first
            fc["events"] = events.upcoming(self.cal, self.m.id, now)
            if screen:
                self._last["screener"] = time.time()
            # news-aware fair value: investigate shocks and top picks (LLM calls, off the compute thread)
            if self.screener.last and self.s.valuation_reviews_per_cycle > 0:
                n = self._safe(self.reviewer.run, self.screener.last, self.screener.shocks, now,
                               self.s.valuation_reviews_per_cycle, self._safe(self._followed) or set())
                if n:
                    COMPUTE.run(self.screener.reapply, priority=self.priority)
            if self.ranker and self.screener.last:
                self.state["swing"] = self._safe(swing.build, self.screener.last, self.screener._prices)  # dips in strong stocks
            if self.book and data:
                self._safe(self._run_book, ranking, data[0], now)
            # today's picks, written once before the open (after the news check above)
            new_picks = self._safe(self.picks.freeze, self.screener.last, fc, now, self._active(), self._bars, self._reviews)
            opt = self._options(fc) if self.m.has_options else None
            self.state["benchmarks"] = self._safe(self.benchmarks.build, fc, eod_iv)
            if screen:
                self._safe(self._log_equity_snapshot)
            cues = self._cues()
            flows = self._safe(self.p.institutional_flows) if self.m.id == "IN" else None
            self._log_predictions(fc)
            self._score_predictions()
            if screen:
                self._safe(self._log_signals)
            self._safe(self._score_signals)
            if screen:
                self._safe(self._look_up, now)
            self.state["followup"] = self._safe(self._follow_up)
            if self.m.has_options:
                if opt:
                    self._safe(self._log_option_trade, opt, fc.get("spot"))
                self._safe(self._score_option_trades)
            self.state.update({
                "status": "ok", "updated_at": now.isoformat(), "cycle_seconds": round(time.time() - t0, 2),
                "market_open": self.cal.is_open(), "data_mode": self.p.name,
                "forecast": fc, "options": opt, "cues": cues, "flows": flows,
                "next_refresh": (self.cal.now() + timedelta(seconds=self.interval())).isoformat(),
                "last_error": None,
            })
            self._run_alerts(news, fc, opt, new_picks)
            self.notifier.broadcast("update", {"market": self.m.id, "updated_at": now.isoformat()})
            return self.state

    def _look_up(self, now: datetime):
        """Search the news for what moved a stock, a sector or the index when nothing stored says why."""
        rows = (self.screener.last or {}).get("rows", [])
        n = self.s.news_lookups * (1 if self._active() else 2)
        if n <= 0 or self.s.synthetic or not rows:
            return
        closes = followup.closes_frame({r["symbol"]: self.screener._prices[r["symbol"]] for r in rows if r["symbol"] in self.screener._prices})
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "1y"), self.cal.tz)["close"]
        t = time.time()
        got = self.lookup.run(closes, idx, self.screener.universe, followup.groups_of(rows), self._safe(self._followed) or set(), now, n)
        log.info("%s news searches: %s in %.0fs", self.m.id, got, time.time() - t)

    def _models(self, sentiment: float, inputs: dict, data) -> dict:
        """The CPU-heavy part of a refresh (runs on the compute thread)."""
        self.index.train(inputs=inputs)
        fc = self.index.forecast(sentiment, inputs=inputs)
        if data is not None:
            self.screener.run(data=data)
        return fc

    def screen_now(self) -> dict:
        """The screener on fresh data outside a refresh (command line)."""
        data = self.screener.load()
        if self.ranker:
            self.ranker.refresh(data[0], self.cal.now())
        return self.screener.run(data=data)

    def _run_book(self, ranking: dict | None, prices: dict, now: datetime):
        """The model portfolio: fill what is due, mark it, hold the weekly review."""
        idx = {name: to_tz(self.p.history(sym, "1d", "1y"), self.cal.tz)["close"] for name, sym in (("Nifty 50", "^NSEI"), ("Nifty 500", "^CRSLDX"))}
        self.book.step(ranking, prices, self.screener.universe, now, idx, self._bars)
        self.state["portfolio"] = self.book.report((self.screener.last or {}).get("rows"), now)

    def _bars(self, sym: str) -> pd.DataFrame:
        """A stock's daily bars: the screener's, or fetched for one that has left the list."""
        df = self.screener._prices.get(sym)
        return df if df is not None else to_tz(self.p.history(self.m.ysym(sym), "1d", "2y"), self.cal.tz)

    def maybe_backtest(self):
        """Daily walk-forward backtests (the engine only asks once every market
        has a snapshot). Downloads run on a thread of their own; the fitting is
        queued behind everything else on the compute thread."""
        if time.time() - self._last["backtest"] > 24 * 3600:
            self._last["backtest"] = time.time()
            threading.Thread(target=self._backtests, name=f"backtest-{self.m.id}", daemon=True).start()

    def _backtests(self):
        try:
            inputs, data = self.index.inputs(), self.screener.load()  # network I/O, off the compute thread
            res = COMPUTE.run(self._backtest_models, inputs, data, priority=BACKGROUND)
            self.state["backtests"] = res
            self.store.put(f"backtests:{self.m.id}", res)
        except Exception:
            log.error("%s backtests failed:\n%s", self.m.id, traceback.format_exc())
            return
        if self.m.has_options and self.s.options_backtest_days > 0 and not self.s.synthetic:
            try:
                from .options import backtest as obt
                from .options.bhavcopy import BhavcopyArchive
                arc = BhavcopyArchive(self.s.cache_dir or "data/cache")
                daily = inputs["daily"]
                arc.prefetch(obt.backtest_days(self.index, self.s.options_backtest_days, daily))  # downloads here
                res = COMPUTE.run(obt.run, self.index, self.s.options_backtest_days, archive=arc, inputs=daily,
                                  priority=BACKGROUND)
                if res.get("error"):
                    log.info("%s options backtest: %s", self.m.id, res["error"])
                else:
                    self.store.put(f"options_backtest:{self.m.id}", res)
                    if (self.state.get("options") or {}).get("desk"):  # ranked before this rerun: quote the new record
                        self.state["options"]["desk"]["backtest"] = self._options_record()
            except Exception:
                log.error("%s options backtest failed:\n%s", self.m.id, traceback.format_exc())

    def _backtest_models(self, inputs: dict, data) -> dict:
        return {"index": self.index.run_backtests(inputs=inputs), "screener": self.screener.run_backtest(data=data)}

    @staticmethod
    def _safe(fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            log.info("%s failed: %s", getattr(fn, "__name__", fn), e)
            return None

    # ------------------------------------------------------------------ market data
    def _cues(self) -> list[dict]:
        syms = {self.m.index_name: self.m.index_symbol, **self.m.context, self.m.vix_name: self.m.vix_symbol}
        if not self.s.synthetic:
            syms.update(self.m.global_cues)
        out = []
        for name, sym in syms.items():
            q = self._safe(self.p.quote, sym)
            if q:
                out.append({"name": name, "symbol": sym, "price": q.price, "change_pct": q.change_pct,
                            "ts": q.ts.isoformat()})
        return out

    # ------------------------------------------------------------------ benchmarks
    def _eod_ivs(self) -> dict:
        """Implied vols of every NSE F&O stock and index at the last close
        (one bhavcopy download a day; India only)."""
        if self.p.name == "synthetic":
            return {}
        from .options.bhavcopy import latest_implied_vols
        today = self.cal.now().date()
        hit = getattr(self, "_eod_iv_cache", None)
        if hit and hit[0] == today and time.time() - hit[1] < 1800:
            return hit[2]
        ivs = latest_implied_vols(self.s.cache_dir or "data/cache", today)
        self._eod_iv_cache = (today, time.time(), ivs)
        return ivs

    def _stock_implied_vols(self, symbols: list[str]) -> dict:
        if self.m.id == "IN":
            ivs = (getattr(self, "_eod_iv_cache", None) or (None, None, {}))[2]
            return {s: ivs[s] for s in symbols if s in ivs and ivs[s].get("kind") == "STO"}
        out = {}
        for s in symbols:
            v = self.store.get(f"eqiv:{self.m.id}:{s}")
            if v and v.get("iv"):
                out[s] = v
        return out

    def _refresh_stock_ivs(self, per_cycle: int = 15):
        """US stocks' option-implied vols from Yahoo: a few per refresh, each
        refreshed once a day, so the whole universe fills in within the hour."""
        fn = getattr(self.p, "equity_atm_iv", None)
        syms = list(self.screener.universe)
        if fn is None or not syms:
            return
        today = self.cal.now().date().isoformat()
        stale = [s for s in syms if (self.store.get(f"eqiv:{self.m.id}:{s}") or {}).get("date") != today]
        for sym in stale[:per_cycle]:
            v = self._safe(fn, self.m.ysym(sym))
            self.store.put(f"eqiv:{self.m.id}:{sym}", v or {"date": today, "iv": None})

    def _log_equity_snapshot(self):
        """Once a day, what every source said about every stock; scored after
        10 sessions in equity_benchmarks()."""
        from .benchmarks import equity_snapshot
        rows = (self.screener.last or {}).get("rows", [])
        today = self.cal.now().date()
        if not rows or not self.cal.is_trading_day(today):
            return
        key = f"eqbench:{self.m.id}"
        snaps = self.store.get(key) or {}
        if today.isoformat() not in snaps:
            snaps[today.isoformat()] = equity_snapshot(rows)
            cutoff = (today - timedelta(days=200)).isoformat()
            self.store.put(key, {d: v for d, v in snaps.items() if d >= cutoff})

    def equity_benchmarks(self) -> dict:
        from .benchmarks import equity_scorecard, label_scorecard
        snaps = self.store.get(f"eqbench:{self.m.id}") or {}
        prices = self.screener._prices
        return {"market": self.m.id, **equity_scorecard(snaps, prices), "labels": label_scorecard(snaps, prices) if self.ranker else {},
                "snapshots_logged": len(snaps), "first_snapshot": min(snaps) if snaps else None}

    def swing_setups(self) -> dict:
        return {"market": self.m.id, "currency": self.m.currency, "rated": self.ranker is not None,
                **(self.state.get("swing") or {"setups": [], "considered": 0, "rules": {}})}

    def ranking_state(self) -> dict | None:
        """Whether the ranking is up to date, for the page's notice."""
        behind = self.ranker.behind(self.cal.now()) if self.ranker else None
        return None if behind is None else {"as_of": self.ranker.last()["as_of"], "behind": behind, "stale": behind >= STALE}

    def daily_picks(self) -> dict:
        return {"rated": self.ranker is not None, **self.picks.report(self._bars, self.cal.now(), self._reviews)}

    def portfolio(self) -> dict:
        """The paper portfolio next to what the same rule did in the tests."""
        from .equity import ranking as rk
        ev = rk.evidence() if self.book else {}
        live = (self.state.get("portfolio") or self.book.report((self.screener.last or {}).get("rows"), self.cal.now())) if self.book else {}
        return {"market": self.m.id, "rated": self.book is not None, **live, "tested": {k: ev.get(k) for k in ("from", "to", "companies", "cost_pct", "book", "tax", "certainty", "how_many", "largest")} if ev else None}

    def evidence(self) -> dict:
        """The study behind the labels (India), as published with the app; for a
        market without labels, what the same ranking did there."""
        from .equity import ranking as rk
        return {"market": self.m.id, **(rk.evidence() if self.ranker else {"us": rk.evidence().get("us")})}

    def benchmark_report(self) -> dict:
        return {**self.benchmarks.report(), "equities": self.equity_benchmarks()}

    def _options_record(self) -> dict | None:
        """The options desk's backtest, in the numbers its tab and the alerts quote."""
        bt = self._safe(self.store.get, f"options_backtest:{self.m.id}")
        if not bt or bt.get("error"):
            return None
        d, ev = bt.get("desk") or {}, bt.get("expected_vs_realised") or {}
        return {"trades": d.get("trades"), "return_on_risk": d.get("return_on_risk"), "t_stat": d.get("t_stat"), "avg_expected": ev.get("avg_expected"),
                "avg_realised": ev.get("avg_realised"), "start": bt.get("start"), "end": bt.get("end")}

    def _options(self, fc: dict) -> dict | None:
        """Nifty weekly options ranked under the forecast (India only)."""
        chain = self._safe(self.p.option_chain, "NIFTY")
        if not chain or not fc.get("daily"):
            return None
        now = self.cal.now()
        try:
            exp = datetime.strptime(chain["expiry"], "%d-%b-%Y").date()
        except (TypeError, ValueError):
            exp = self.cal.next_weekly_expiry(now.date(), self.s.weekly_expiry_weekday)
        t_years = max((self.cal.session_close(exp) - now).total_seconds(), 1800) / (365 * 86400)
        path = fc["daily"]["path"]
        pt = next((p for p in path if p["date"] == exp.isoformat()), None)
        if pt is None:  # expiry beyond the daily path: scale the last point
            pt = path[-1]
        q = {0.05: pt["q05"], 0.25: pt["q25"], 0.5: pt["q50"], 0.75: pt["q75"], 0.95: pt["q95"]}
        # undo the bands' coverage-safe widening: expected values need the plain
        # (unbiased) distribution, or buying options would look better than it is
        skill = fc["daily"].get("skill") or {}
        sessions = len([d for d in self.cal.next_trading_days(now.date(), 12) if d <= exp])
        h = sessions or 1
        hs = sorted(int(k) for k in skill) or [h]
        infl = float((skill.get(min(hs, key=lambda k: abs(k - h))) or skill.get(str(min(hs, key=lambda k: abs(k - h))))
                      or {}).get("band_inflation") or 1.0)
        if infl > 1.0:
            q = {k: q[0.5] + (v - q[0.5]) / infl for k, v in q.items()}
        # No view on direction: the range is moved to average what the option prices themselves put the
        # index at, and only its width is compared with theirs. The forecast's view is the next opening
        # gap, which nobody can buy at last night's prices, and the desk did better without it
        # (research/desk.py). Failing two-sided prices, the index plus interest.
        r = self.s.risk_free_rate
        res = rank_strategies(chain, q, self.s.nifty_lot_size, t_years,
                              forward=market_forward(chain["rows"], chain["spot"], t_years, r) or chain["spot"] * math.exp(r * t_years))
        res["expiry_forecast"] = {"date": exp.isoformat()}
        # the paper desk only trades expiries 1..N sessions out (0DTE and far
        # expiries are outside what its forecast and backtest cover)
        max_s = self.s.options_max_sessions or 99
        res["desk"] = {"sessions_to_expiry": sessions, "max_sessions": self.s.options_max_sessions,
                       "active": 1 <= sessions <= max_s, "shut": not self.cal.is_open(now),
                       # option prices include these events; the forecast's range does not
                       "events": [events.describe(e, self.cal.tz)
                                  for e in events.events_between(now, self.cal.session_close(exp), self.m.id)]}
        if record := self._options_record():
            res["desk"]["backtest"] = record
        res["chain"] = [r for r in chain["rows"] if abs(r["strike"] - chain["spot"]) <= 800]
        return res

    # ------------------------------------------------------------------ track record
    def _log_predictions(self, fc: dict):
        made = self.cal.now().isoformat()
        spot = fc.get("spot")
        sym = self.m.index_symbol
        if not spot:
            return
        for p in (fc.get("daily") or {}).get("path", [])[:5]:
            target = datetime.fromtimestamp(p["t"], self.cal.tz).isoformat()
            self.store.log_prediction(made, target, sym, "daily", spot, p, p["p_up"])
        intr = (fc.get("intraday") or {}).get("path", [])
        n = self.index.session_bars
        for k in (11, n - 1):  # ~1 hour and ~1 session ahead
            if len(intr) > k:
                p = intr[k]
                target = datetime.fromtimestamp(p["t"], self.cal.tz).isoformat()
                pu = fc["intraday"]["horizons"].get(str(k + 1), {}).get("p_up", 0.5)
                self.store.log_prediction(made, target, sym, f"intraday_{k + 1}bars", fc["intraday"].get("from") or spot, p, pu)

    def _log_signals(self):
        """Paper-trade the ranking's signals as they were tested: a stock that is on
        the buy list (or whose results the market has just liked) at one close is
        bought at the next open. Written down once that session has opened."""
        scr, now = self.screener.last or {}, self.cal.now()
        rec, today = scr.get("ranking"), now.date()
        if not rec or not self.cal.is_trading_day(today) or now < datetime.combine(today, self.cal.open, self.cal.tz):
            return
        if not (self.cal.previous_trading_day(self.cal.previous_trading_day(today)).isoformat() <= rec["as_of"] < today.isoformat()):
            return  # after the close it is already tomorrow's ranking; an old one isn't today's signal
        idx = self._open_on(self._bars(self.m.index_symbol), today)
        for r in scr["rows"]:
            kind = "Good results" if r.get("good_results") else r["signal"] if r["signal"] == "Buy list" else None
            entry = self._open_on(self.screener._prices.get(r["symbol"]), today) if kind and idx else None
            if entry:
                due = self.cal.next_trading_days(date.fromisoformat(rec["as_of"]), RESULTS_HOLD)[-1].isoformat() if kind == "Good results" else None
                self.store.open_signal(self.m.id, r["symbol"], kind, r.get("score") or 0, now.isoformat(), today.isoformat(), entry, None, None, due,
                                       self.m.index_symbol, idx, self.screener.cost)

    @staticmethod
    def _open_on(df: pd.DataFrame | None, d: date) -> float | None:
        o = [] if df is None or df.empty else df["open"][[ts.date() == d for ts in df.index]]
        return float(o.iloc[-1]) if len(o) and o.iloc[-1] > 0 else None

    def _close_ranked(self, r: dict, idx: pd.DataFrame, now: datetime) -> bool:
        """End a signal of the ranking when its rule says so: at the open after the
        weekly review that dropped it, or (results) at the close of its last session."""
        df = self._bars(r["symbol"])
        entry = self._open_on(df, date.fromisoformat(r["entry_date"])) or r["entry"]  # on today's price basis
        if r["due_date"]:
            due = date.fromisoformat(r["due_date"])
            if due > self._last_over(now):
                return False
            c = df["close"][[ts.date() <= due for ts in df.index]].dropna()
            i = idx["close"][[ts.date() <= due for ts in idx.index]].dropna()
            out = (due, float(c.iloc[-1]), float(i.iloc[-1]), "time") if len(c) and len(i) else None
        else:
            s = sold_on(self._reviews, r["symbol"], date.fromisoformat(r["entry_date"]))
            later = df[[ts.date() >= s[0] for ts in df.index]] if s and s[0] <= now.date() else df[:0]
            if later.empty:  # kept, or not trading yet
                return False
            d = later.index[0].date()
            out = (d, float(later["open"].iloc[0]), self._open_on(idx, d), "rank")
        if out and out[1] > 0:
            self.store.close_signal(r["id"], out[0].isoformat(), out[1], out[2], out[3], entry=entry)
        return bool(out)

    CLOSE_IS_OUT = timedelta(minutes=45)  # after the session: the closing auction and the data source need their time

    def _last_over(self, now: datetime) -> date:
        """The last day whose official close is out. "The market is shut" doesn't say
        that: it is shut before the open too, when a source may already have a bar
        for the day, made from the morning's auction."""
        return now.date() - timedelta(days=now < self.cal.session_close(now.date()) + self.CLOSE_IS_OUT)

    def _score_signals(self):
        """Close paper trades that are over. The ranking's by its weekly rule; those
        from before it once their target, stop or time limit was reached. Days
        are checked from the session after entry; if a day touched both the stop
        and the target, the stop is assumed (the conservative reading)."""
        now = self.cal.now()
        over = self._last_over(now)
        open_ = self.store.open_signals(self.m.id)
        if not open_:
            return
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "2y"), self.cal.tz)
        idx_close = {d: float(c) for d, c in zip(idx.index.date, idx["close"])}
        for r in open_:
            if r["signal"] in RANKED:
                self._safe(self._close_ranked, r, idx, now)
                continue
            h = self._bars(r["symbol"])
            if h.empty:
                continue
            entry_d = date.fromisoformat(r["entry_date"])
            due_d = date.fromisoformat(r["due_date"])
            have = set(h.index.date)
            if any(entry_d < d <= min(due_d, over) and d not in have for d in idx_close if (now.date() - d).days <= 3):
                continue  # a recent session's prices are missing, not in the exchange's file yet: the stop may have been hit on it
            window = h[(h.index.date > entry_d) & (h.index.date <= min(due_d, over))]  # a day counts once it is over
            exit_ = None
            for ts, bar in window.iterrows():
                if r["stop"] and bar["low"] <= r["stop"]:
                    exit_ = (ts.date(), min(r["stop"], bar["open"]), "stop")  # a gap down fills at the open
                elif r["target"] and bar["high"] >= r["target"]:
                    exit_ = (ts.date(), max(r["target"], bar["open"]), "target")
                if exit_:
                    break
            # its last day's close, or the one before it if there was no trading that day
            if exit_ is None and due_d <= over and len(window) and (window.index[-1].date() == due_d or h.index[-1].date() > due_d):
                exit_ = (window.index[-1].date(), float(window["close"].iloc[-1]), "time")
            if exit_:
                d, px, outcome = exit_
                self.store.close_signal(r["id"], d.isoformat(), float(px), idx_close.get(d), outcome)

    def _follow_up(self) -> dict:
        """Where every open and recently closed signal stands (see followup.py)."""
        now = self.cal.now()
        since = (now.date() - timedelta(days=followup.KEEP_DAYS)).isoformat()
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "2y"), self.cal.tz)["close"]
        signals = self.store.signals_since(self.m.id, since)
        rep = followup.build(signals, self.screener.last, self.screener._prices, idx, self.cal, now, self.m.currency_symbol, self._reviews,
                             told=lambda key: self.store.recent_alert(key, ""))
        first = {}
        for x in rep["signals"]:  # what happened since each was bought
            first[x["symbol"]] = min(first.get(x["symbol"], "9999"), x["entry_date"])
        ev = self._safe(lambda: self.context.events(list(first), self.screener.universe, first, n=3)) or {}
        big = followup.big_days(followup.closes_frame({s: df for s, df in self.screener._prices.items() if s in first}), n=12)
        on = self._safe(lambda: self.context.on_big_days(big, self.screener.universe)) or {}
        for x in rep["signals"]:
            x["events"] = followup.reasons_first(x, big.get(x["symbol"], []), on.get(x["symbol"], {}), ev.get(x["symbol"], []))
        return rep

    def follow_up(self) -> dict:
        rec = self.store.signal_record(self.m.id)
        return {"market": self.m.id, "rated": self.ranker is not None, **(self.state.get("followup") or {"signals": []}), "record": rec["summary"], "old_record": rec["old"]}

    def closes(self) -> dict:
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "1y"), self.cal.tz)["close"]
        rows = (self.screener.last or {}).get("rows", [])
        syms, ctx = [r["symbol"] for r in rows], self.context
        new = self._safe(lambda: ctx.events(syms, self.screener.universe, n=3)) or {}
        big = followup.big_days(followup.closes_frame({s: df for s, df in self.screener._prices.items() if s in set(syms)}), n=12)
        on = self._safe(lambda: ctx.on_big_days(big, self.screener.universe)) or {}
        for s, days in (self._safe(self.lookup.nothing_found) or {}).items():  # searched in vain: the page says so
            for d in days & {b for _, b, _ in big.get(s, [])}:
                on.setdefault(s, {}).setdefault(d, [])
        whole = idx.dropna().to_frame("index").set_axis([ts.date() for ts in idx.dropna().index])
        market = self._safe(lambda: ctx.market_days(followup.big_days(whole, n=12, least=0.004).get("index", []))) or {}
        # a sector's story is every member's: told once, and pointed to
        stories = list({(e["when"], e["title"]): e for xs in [*new.values(), *(x for d in on.values() for x in d.values())] for e in xs}.values())
        at = {(e["when"], e["title"]): i for i, e in enumerate(stories)}
        ref = lambda xs: [at[(e["when"], e["title"])] for e in xs]
        return {"market": self.m.id, "index_name": self.m.index_name, **followup.closes_payload(self.screener._prices, idx, rows), "stories": stories,
                "events": {s: ref(xs) for s, xs in new.items()}, "on_days": {s: {d: ref(xs) for d, xs in ds.items()} for s, ds in on.items()}, "market_days": market,
                "news_from": min((x["published"][:10] for x in self._safe(ctx.recent) or []), default=None)}

    # options desk: paper-trade the top pick, settle at expiry
    OPTION_ENTRY_AFTER = dtime(10, 0)  # skip the noisy first 45 minutes of the session
    NSE_FILE_BY = timedelta(hours=12)            # NSE's options file of the day is out long before that

    @staticmethod
    def _option_fill(leg: dict) -> float:
        """Paper fill with slippage against us: half a point or 1% of the premium,
        whichever is larger (the chain shows last-traded prices, not our fills)."""
        prem = float(leg["premium"])
        slip = max(0.5, 0.01 * prem)
        return prem + slip if leg["side"] == "BUY" else max(prem - slip, 0.05)

    def _log_option_trade(self, opt: dict, spot: float | None):
        """Paper-trade the options desk's top-ranked strategy: at most one position
        per trading day and expiry, taken after 10:00 and only if its expected
        value stays positive after slippage. Held to expiry and cash-settled, as
        Nifty options are, at the level NSE uses."""
        if not opt.get("strategies") or not self.cal.is_open() or not (opt.get("desk") or {}).get("active"):
            return
        now = self.cal.now()
        if now.time() < self.OPTION_ENTRY_AFTER:
            return
        best = opt["strategies"][0]
        lot = int(opt.get("lot_size") or self.s.nifty_lot_size)
        legs = [{**leg, "fill": round(self._option_fill(leg), 2)} for leg in best["legs"]]
        slippage = sum(abs(leg["fill"] - leg["premium"]) for leg in legs) * lot
        ev = float(best.get("expected_pnl_per_lot") or 0) - slippage
        if ev <= 0:
            return
        net = -sum((1 if leg["side"] == "BUY" else -1) * leg["fill"] for leg in legs) * lot
        self.store.open_option_trade(
            self.m.id, "NIFTY", now.isoformat(), now.date().isoformat(), opt["expiry_forecast"]["date"],
            best["name"], best.get("view") or "", legs, lot, float(spot or opt["summary"].get("spot") or 0), net, ev,
            float(best.get("prob_profit") or 0), best.get("max_loss_per_lot"), COST_PER_LEG * len(legs))

    @staticmethod
    def option_pnl(legs: list[dict], settle: float, lot: int, cost: float) -> float:
        pts = 0.0
        for leg in legs:
            intrinsic = max(settle - leg["strike"], 0.0) if leg["type"] == "C" else max(leg["strike"] - settle, 0.0)
            pts += (1 if leg["side"] == "BUY" else -1) * (intrinsic - leg["fill"])
        return pts * lot - cost

    def _settlement(self, exp: date, now: datetime) -> tuple[float, bool] | None:
        """(the level options that expired on `exp` settled at, whether that is NSE's own
        figure). NSE's file has it in the evening; until then nothing, and if it is still
        missing the next day, the same figure from our own prices: the index's average over
        the last half hour (before December 2026 its official close)."""
        known, key = self.store.get("nse_settlements") or {}, exp.isoformat()
        if key not in known and hasattr(self.p, "option_settlement"):
            level = self._safe(self.p.option_settlement, exp)
            if level:
                self.store.put("nse_settlements", {**known, key: level})
                return level, True
            if now < self.cal.session_close(exp) + self.NSE_FILE_BY:
                return None
        if key in known:
            return known[key], True
        end = self.cal.session_close(exp)
        if exp >= SETTLES_ON_AVERAGE:
            b = to_tz(self.p.history(self.m.index_symbol, "5m", "60d"), self.cal.tz)
            b = b[(b.index >= end - timedelta(minutes=30)) & (b.index < end)]
            if len(b) >= 4:
                return float(((b["high"] + b["low"] + b["close"]) / 3).mean()), False
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "3mo"), self.cal.tz)
        close_on = {d: float(c) for d, c in zip(idx.index.date, idx["close"])}
        if exp in close_on:
            return close_on[exp], False
        before = [d for d in close_on if d <= exp]  # the day is missing: wait, then use the last close before it
        return (close_on[max(before)], False) if before and (now.date() - exp).days >= 4 else None

    def _score_option_trades(self):
        """Settle the paper trades that have expired. One settled on a figure of our own,
        or at the official close, is corrected once NSE's level is known."""
        now, levels = self.cal.now(), {}
        since = max(SETTLES_ON_AVERAGE, now.date() - timedelta(days=30)).isoformat()
        done = [r for r in self.store.option_trade_record(self.m.id)["closed"] if r["expiry"] >= since]
        for r in self.store.open_option_trades(self.m.id) + done:
            exp = date.fromisoformat(r["expiry"])
            if now < self.cal.session_close(exp) + self.CLOSE_IS_OUT:
                continue
            if exp not in levels:
                levels[exp] = self._settlement(exp, now) or (None, False)
            level, official = levels[exp]
            if level is None or r["settle"] is not None and (not official or abs(r["settle"] - level) < 0.01):
                continue
            pnl = self.option_pnl(r["legs"], level, r["lot_size"], r["cost"] or 0.0)
            self.store.close_option_trade(r["id"], exp.isoformat(), level, pnl, "win" if pnl > 0 else "loss")

    def _score_predictions(self):
        """Score every logged forecast whose target has passed: ours for the
        main index (daily and intraday) and, for the benchmarked indices, ours
        and every other source's daily forecasts."""
        now = self.cal.now()
        before = (now - timedelta(minutes=10)).isoformat()
        syms = [self.m.index_symbol] + [s for s in self.benchmarks.symbols() if s != self.m.index_symbol]
        closed = self._last_over(now)
        for sym in syms:
            pend = self.store.pending_predictions(before, sym)
            if not pend:
                continue
            daily = to_tz(self.p.history(sym, "1d", "1y"), self.cal.tz)
            bars = None
            for r in pend:
                t = pd.Timestamp(r["target"]).tz_convert(self.cal.tz)
                if r["horizon"] == "daily":
                    d = daily[daily.index.date == t.date()]
                    if len(d) and t.date() <= closed:
                        self.store.score_prediction(r["id"], float(d["close"].iloc[-1]))
                else:  # the forecast is for the close of the bar that starts at t
                    if bars is None:
                        bars = self.index.to_official_close(to_tz(self.p.history(sym, "5m", "60d"), self.cal.tz), daily["close"])
                    b = bars[bars.index == t]
                    if len(b) and (t.date() <= closed or t < self.cal.session_close(t.date()) - timedelta(minutes=5)):
                        self.store.score_prediction(r["id"], float(b["close"].iloc[0]))

    # ------------------------------------------------------------------ alerts
    def _followed(self) -> set[str]:
        """Stocks the app has told people to buy or hold: open signals, the last
        list of picks and the model portfolio. News about these comes first."""
        out = {r["symbol"] for r in self.store.open_signals(self.m.id)}
        if days := self.picks.days():
            out |= {p["symbol"] for p in (self.picks.get(days[0]) or {}).get("picks", [])}
        pf = self.state.get("portfolio") or {}
        return out | {x["symbol"] for x in (pf.get("holdings") or []) + ((pf.get("orders") or {}).get("buy") or [])}

    def _run_alerts(self, news: dict, fc: dict, opt: dict | None, new_picks: dict | None = None):
        cands = rules.picks_alerts(new_picks, self.m)
        active = self._active()
        if active:  # price-based alerts only around live trading, so prices are fresh
            cands += rules.index_alerts(fc, self.s, self.m)
        if self.m.has_options and self.cal.is_open():
            cands += rules.options_alerts(opt, self.s, self.m)
        now = self.cal.now()
        day_start = datetime.combine(now.date(), dtime(0, 0), self.cal.tz).isoformat()
        said = {x for a in self.store.alerts(300, self.m.id) if a["kind"] == "news" and a["created"] >= day_start for x in a["payload"].get("said", [])}
        cands += rules.news_alerts(news, self.s, self.m, self._safe(self._followed) or set(), self._safe(self.screener.moves),
                                   lambda sym, it: self.context.own(sym, it, self.screener.universe), said)
        orders = (self.state.get("portfolio") or {}).get("orders")
        if orders and orders.get("pending") is not None and orders["for"] >= now.date().isoformat() and not orders.get("done"):
            cands += rules.portfolio_alerts(orders, self.m, now)
        if self.screener.last:
            cands += rules.review_alerts(self.screener.last, self.s, self.m, now)
        cands += rules.outage_alerts(self.llm.outages(), self.m, now)
        if self.cal.is_trading_day(now.date()) and (active or now.time() >= self.cal.open):  # before the open too: that is when to sell
            cands += followup.alerts(self.state.get("followup"), self.m, now, told=lambda key: self.store.recent_alert(key, ""))
        cands += rules.brief_alerts(self.state, self.screener.last, news, self.s, self.m, now)
        since = (now - timedelta(minutes=self.s.alert_cooldown_minutes)).isoformat()
        for key, kind, title, body, prio, payload in cands:
            # an exit and a week's portfolio trades are said once; one brief and one list a day
            if self.store.recent_alert(key, "" if kind in ("exit", "portfolio") else day_start if kind in ("brief", "system", "picks") else since):
                continue
            body = body + "\n— model output, not investment advice."
            delivered = self.notifier.send(title, body, prio, tags=[kind, self.m.id.lower()], payload=payload)
            self.store.save_alert({"created": self.cal.now().isoformat(), "kind": kind, "key": key, "title": title,
                                   "body": body, "payload": payload, "market": self.m.id}, delivered)

    # ------------------------------------------------------------------ stock pages
    def stock_detail(self, sym: str) -> dict:
        sym = self.m.base(sym.upper())  # RELIANCE.NS and RELIANCE are the same page
        hit = self._stock_cache.get(sym)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        y = self.m.ysym(sym)
        hist = to_tz(self.p.history(y, "1d", "5y"), self.cal.tz)
        if hist.empty:
            return {"error": f"no data for {sym}"}
        fund = self.p.fundamentals(y)
        row = next((r for r in (self.screener.last or {}).get("rows", []) if r["symbol"] == sym), None)
        vix = to_tz(self.p.history(self.m.vix_symbol, "1d", "5y"), self.cal.tz)["close"]
        tilt = 0.1 * self.news.symbol_sentiment(sym)["tilt"]
        try:
            fc = COMPUTE.run(self._stock_forecast, hist, vix, tilt, priority=INTERACTIVE)
        except Exception as e:
            log.info("stock forecast %s failed: %s", sym, e)
            fc = {}
        news = [it for it in self.news.snapshot(500)["items"] if sym in (it.get("symbols") or [])][:20]
        events = (self._safe(lambda: self.context.events([sym], self.screener.universe, n=14)) or {}).get(sym, [])
        out = {
            "symbol": sym, "market": self.m.id, "currency": self.m.currency,
            "fundamentals": {k: v for k, v in fund.items() if k != "longBusinessSummary"},
            "summary": fund.get("longBusinessSummary"), "screen": row, "screen_generated_at": (self.screener.last or {}).get("generated_at"), "forecast": fc,
            # the exchange's own next sessions (holidays skipped), for the forecast's time axis
            "next_sessions": [x.isoformat() for x in self.cal.next_trading_days(hist.index[-1].date(), 15)],
            "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close, "v": r.volume}
                        for ts, r in hist.tail(400).iterrows()],
            "news": news, "events": events, "news_sentiment": self.news.symbol_sentiment(sym),
            "report": self.store.get(f"report:{self.m.id}:{sym}"),
        }
        self._stock_cache[sym] = (time.time(), out)
        return out

    def _stock_forecast(self, hist: pd.DataFrame, vix: pd.Series, tilt: float) -> dict:
        """1-15 session forecast for one stock (runs on the compute thread)."""
        f = daily_features(hist, vix)
        vix_al = IndexService._align_daily(vix, hist.index)
        m = MultiHorizonForecaster([1, 2, 5, 10, 15], self.m.days_per_year, 20, max_iter=80,
                                   vol_model=self.s.daily_vol_model).fit(f, hist["close"], vix_al)
        pred = m.predict_last(f, hist["close"], vix_al, tilt)
        return {str(h): {"p_up": d["p_up"], **{f"q{int(q*100):02d}": v for q, v in d["q"].items()},
                         "shrink": d["metrics"]["shrink"], "val_hit_rate": d["metrics"]["val_hit_rate"]}
                for h, d in pred.items()}

    def analyst_report(self, sym: str) -> dict:
        sym = self.m.base(sym.upper())
        d = self.stock_detail(sym)
        if "error" in d:
            return d
        sys_prompt = (f"You are {self.m.analyst_role}. Write a crisp, evidence-based report for a retail investor who holds for "
                      "one to several months. Prices are in "
                      f"{self.m.currency}. Use the data provided; if you search the web, cite sources. Be explicit about "
                      "uncertainty and never promise returns. `screener` holds the stock's place in a tested ranking (score, 0-100), its "
                      "label and what stocks with that label did over 21 and 63 sessions after costs (win_*, avg_*, excess_* against the "
                      "average stock): start from those base rates and say so when your view differs. Do not give a short-term price target "
                      "or a tight stop: in tests both lost money. Sections: Verdict, Why it ranks where it does, Valuation (vs sector and "
                      "history), Earnings quality & balance sheet, What has happened lately (news and filings), Catalysts (including the "
                      "next results date), Risks, Position sizing (how much one stock can lose), What would change my mind.")
        payload = {
            "symbol": sym, "market": self.m.name, "currency": self.m.currency, "fundamentals": d["fundamentals"],
            "screener": d["screen"], "model_forecast_by_horizon_days": d["forecast"],
            "recent_headlines": [f"{n['published'][:16]} {n['title']} (sentiment {n['sentiment']:+.2f})" for n in d["news"]],
            "sector_news_and_exchange_filings": [f"{e['when'][:16]} [{e['source']}] {e['title']}" for e in d.get("events", []) if e["kind"] != "news"],
            f"{self.m.index_name}_outlook": (self.state.get("forecast") or {}).get("headline"),
            "price_last_60d": [round(x["c"], 2) for x in d["history"][-60:]],
        }
        with self.llm.task("analyst report", self.m.id):
            text, by = self.llm.analyst(sys_prompt, "Data (JSON):\n" + json.dumps(payload, default=str)[:60000])
        if not text:
            text, by = self._rule_report(d, self.m.currency_symbol), "rules"
        rep = {"symbol": sym, "market": self.m.id, "generated_at": self.cal.now().isoformat(), "by": by, "text": text}
        self.store.put(f"report:{self.m.id}:{sym}", rep)
        if sym in self._stock_cache:
            self._stock_cache[sym][1]["report"] = rep
        return rep

    @staticmethod
    def _rule_report(d: dict, cur: str = "") -> str:
        r, f, fc = d.get("screen") or {}, d["fundamentals"], d.get("forecast") or {}
        place = "" if r.get("score") is None or r.get("signal") == "Not rated" else f" (rank {shown(r['score'])} of 100)"
        lines = [f"# {d['symbol']}: {r.get('signal', 'n/a')}{place}", ""]

        def pct(x):
            return "n/a" if x is None else f"{100 * x:.1f}%"

        def px(x):
            return "n/a" if x is None else f"{cur}{x:,.2f}"
        lines += [
            "## Valuation",
            f"- P/E {f.get('trailingPE', 'n/a')} vs sector median {r.get('sector_pe', 'n/a')}; P/B {f.get('priceToBook', 'n/a')}",
            f"- Blended fair value {px(r.get('fair_value'))} → upside {r.get('upside_pct', 'n/a')}%",
            f"- Analyst mean target {px(f.get('targetMeanPrice'))} from {f.get('numberOfAnalystOpinions', 'n/a')} analysts",
            "## Quality",
            f"- ROE {pct(f.get('returnOnEquity'))}, net margin {pct(f.get('profitMargins'))}, D/E {f.get('debtToEquity', 'n/a')}",
            f"- Earnings growth {pct(f.get('earningsGrowth'))}, revenue growth {pct(f.get('revenueGrowth'))}",
        ]
        if r.get("earnings_date"):
            n = r.get("earnings_in_sessions")
            lines.append(f"- Next results {r['earnings_date']}" + (f" ({n} sessions away)" if n is not None else ""))
        lines.append("## Model forecast")
        for h in ("5", "10", "15"):
            if h in fc:
                x = fc[h]
                lines.append(f"- {h}d: median {px(x['q50'])} (90% {px(x['q05'])}–{px(x['q95'])}), P(up) {100 * x['p_up']:.0f}%"
                             f"{' — no validated edge, treat as a range only' if x['shrink'] == 0 else ''}")
        if r.get("win_63") is not None:
            lines += ["## What stocks like this went on to do",
                      f"- After a month: {r['win_21']:.0f} of 100 were up, {r['avg_21']:+.1f}% on average after costs",
                      f"- After three months: {r['win_63']:.0f} of 100 were up, {r['avg_63']:+.1f}% on average; {r['excess_63']:+.1f}% against the average stock",
                      f"- Likely range in three months: {px(r.get('low_63'))} to {px(r.get('high_63'))} (8 times in 10)"]
        for c in r.get("cautions") or []:
            lines.append(f"- Look twice: {c['text']}")
        if d.get("events"):
            lines += ["## What happened lately", *(f"- {e['when'][:10]}: {e['title']} ({e['source']})" for e in d["events"][:6])]
        lines += ["", "_Set XAI_API_KEY or ANTHROPIC_API_KEY for a full LLM-written analyst report._"]
        return "\n".join(lines)

    # ------------------------------------------------------------------ summary
    def summary(self) -> dict:
        s = self.state
        return {**self.m.meta(), "rated": self.ranker is not None, "open": self.cal.is_open(), "status": s.get("status"),
                "updated_at": s.get("updated_at"), "next_refresh": s.get("next_refresh"),
                "now": self.cal.now().isoformat(), "last_error": s.get("last_error")}


class Engine:
    """All enabled markets (MARKETS setting, default "IN,US")."""

    def __init__(self, settings=None, provider=None, markets: str | list[str] | None = None):
        self.s = settings or get_settings()
        self.p = provider or get_provider()
        self.store = Store(self.s.db_path)
        self.llm = LLM(self.s, self.store)
        self.notifier = Notifier(self.s)
        self.markets = get_markets(self.s, markets)
        self.desks = {mid: MarketDesk(m, self.s, self.p, self.store, self.llm, self.notifier)
                      for mid, m in self.markets.items()}
        self.default = next(iter(self.desks))
        for mid, d in self.desks.items():  # when refreshes queue up together, the default market's runs first
            d.priority = REFRESH if mid == self.default else REFRESH + 0.5
        self._stop = threading.Event()

    def desk(self, mid: str | None = None) -> MarketDesk:
        mid = (mid or self.default).upper()
        if mid not in self.desks:
            raise KeyError(mid)
        return self.desks[mid]

    def desk_for_symbol(self, sym: str, mid: str | None = None) -> MarketDesk:
        if mid:
            return self.desk(mid)
        sym = sym.upper()
        for d in self.desks.values():
            if sym in d.screener.universe:
                return d
        return self.desk()

    # ------------------------------------------------------------------ loops
    def start(self):
        for mid, d in self.desks.items():
            threading.Thread(target=self._loop, args=(d,), name=f"engine-{mid}", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self, d: MarketDesk):
        while not self._stop.is_set():
            if d.due():
                try:
                    d.cycle()
                except Exception:
                    log.error("%s cycle failed:\n%s", d.m.id, traceback.format_exc())
                    d.state["last_error"] = traceback.format_exc(limit=-4)  # the innermost frames say where
                    d.state["status"] = "ok" if d.state.get("updated_at") else "error"
                    d.state["next_refresh"] = (d.cal.now() + timedelta(seconds=d.interval())).isoformat()
            if all(x.state.get("updated_at") for x in self.desks.values()):
                d.maybe_backtest()
            self._stop.wait(15)

    def costs(self) -> dict:
        from . import costs
        fx = None
        d = self.desks.get("IN") or self.desks.get(self.default)
        for c in (d.state.get("cues") or []) if d else []:
            if c.get("name") == "USD/INR" and c.get("price"):
                fx = float(c["price"])
        rep = costs.report(self.store, self.s, fx, outages=self.llm.outages())
        rep["blocked"] = self.llm.blocked
        return rep

    def cycle(self, mid: str | None = None) -> dict:
        """Refresh one market, or all of them (returns {market: state})."""
        if mid:
            return self.desk(mid).cycle()
        return {m: d.cycle() for m, d in self.desks.items()}

    @property
    def state(self) -> dict:  # the default market's snapshot
        return self.desk().state
