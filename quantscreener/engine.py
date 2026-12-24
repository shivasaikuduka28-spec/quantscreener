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
from .equity.review import ValuationReviewer
from .equity import swing
from .equity.screener import Screener
from .features import daily_features
from .llm.client import LLM
from .markets import Market, get_markets
from .models.forecaster import MultiHorizonForecaster
from .models.index import IndexService
from .news.engine import NewsEngine
from .notify.channels import Notifier
from .options.strategies import COST_PER_LEG, rank_strategies
from .picks import DailyPicks
from .storage import Store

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
            # other forecasts' inputs, fetched before the screener builds its rows
            eod_iv = (self._safe(self._eod_ivs) or {}) if self.m.id == "IN" else {}
            if self.m.id == "US":
                self._safe(self._refresh_stock_ivs)
            fc = COMPUTE.run(self._models, news["sentiment"]["score"], inputs, data, priority=self.priority)
            # scheduled events over the next sessions, each with the session whose close it moves first
            fc["events"] = events.upcoming(self.cal, self.m.id, now)
            if screen:
                self._last["screener"] = time.time()
            # news-aware fair value: investigate shocks and top picks (LLM calls, off the compute thread)
            if self.screener.last and self.s.valuation_reviews_per_cycle > 0:
                n = self._safe(self.reviewer.run, self.screener.last, self.screener.shocks, now,
                               self.s.valuation_reviews_per_cycle)
                if n:
                    COMPUTE.run(self.screener.reapply_reviews, priority=self.priority)
            # swing setups: strong-signal stocks with a dip to buy and a rebound to sell
            if self.screener.last and getattr(self.screener, "_prices", None):
                self.state["swing"] = self._safe(lambda: COMPUTE.run(swing.build, self.screener.last, self.screener._prices,
                                                                     self.screener.cost, priority=self.priority))
            # today's picks, written once before the open (after the news check above)
            new_picks = self._safe(self.picks.freeze, self.screener.last, fc, now, self._active(), self._year)
            opt = self._options(fc) if self.m.has_options else None
            self.state["benchmarks"] = self._safe(self.benchmarks.build, fc, eod_iv)
            if screen:
                self._safe(self._log_equity_snapshot)
            cues = self._cues()
            flows = self._safe(self.p.institutional_flows) if self.m.id == "IN" else None
            self._log_predictions(fc)
            self._score_predictions()
            if screen:
                self._safe(self._log_signals, fc)
            self._safe(self._score_signals)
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

    def _models(self, sentiment: float, inputs: dict, data) -> dict:
        """The CPU-heavy part of a refresh (runs on the compute thread)."""
        self.index.train(inputs=inputs)
        fc = self.index.forecast(sentiment, inputs=inputs)
        if data is not None:
            self.screener.run({**fc["daily"], "spot": fc.get("spot")} if fc.get("daily") else None, data=data)
        return fc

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
        from .benchmarks import equity_scorecard
        snaps = self.store.get(f"eqbench:{self.m.id}") or {}
        prices = getattr(self.screener, "_prices", None) or {}
        return {"market": self.m.id, **equity_scorecard(snaps, prices),
                "snapshots_logged": len(snaps), "first_snapshot": min(snaps) if snaps else None}

    def swing_setups(self) -> dict:
        return {"market": self.m.id, "currency": self.m.currency, **(self.state.get("swing") or {"setups": [], "considered": 0, "rules": {}})}

    def daily_picks(self) -> dict:
        return self.picks.report(self._year, self.cal.now())

    def _year(self, sym: str) -> pd.DataFrame:
        return to_tz(self.p.history(self.m.ysym(sym), "1d", "1y"), self.cal.tz)

    def benchmark_report(self) -> dict:
        return {**self.benchmarks.report(), "equities": self.equity_benchmarks()}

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
        # Re-centre on the live chain spot, then on the forward: option prices are
        # fair against S*e^(rT), so a forecast with no view must land on the
        # forward or the ranking would mistake cost-of-carry for an edge in puts.
        base = fc.get("spot") or chain["spot"]
        carry = math.exp(self.s.risk_free_rate * t_years)
        q = {k: v * chain["spot"] / base * carry for k, v in q.items()}
        res = rank_strategies(chain, q, self.s.nifty_lot_size, t_years)
        res["expiry_forecast"] = {"date": exp.isoformat(), **{f"q{int(k*100):02d}": v for k, v in q.items()}}
        # the paper desk only trades expiries 1..N sessions out (0DTE and far
        # expiries are outside what its forecast and backtest cover)
        max_s = self.s.options_max_sessions or 99
        res["desk"] = {"sessions_to_expiry": sessions, "max_sessions": self.s.options_max_sessions,
                       "active": 1 <= sessions <= max_s,
                       # option prices include these events; the forecast's range does not
                       "events": [events.describe(e, self.cal.tz)
                                  for e in events.events_between(now, self.cal.session_close(exp), self.m.id)]}
        bt = self._safe(self.store.get, f"options_backtest:{self.m.id}")
        if bt and not bt.get("error"):
            d, ev = bt.get("desk") or {}, bt.get("expected_vs_realised") or {}
            res["desk"]["backtest"] = {"trades": d.get("trades"), "return_on_risk": d.get("return_on_risk"),
                                       "t_stat": d.get("t_stat"), "avg_expected": ev.get("avg_expected"),
                                       "avg_realised": ev.get("avg_realised"), "start": bt.get("start"),
                                       "end": bt.get("end")}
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
                self.store.log_prediction(made, target, sym, f"intraday_{k + 1}bars", spot, p, pu)

    BUY_SIGNALS = ("Strong buy candidate", "Buy candidate")
    SIGNAL_SESSIONS = 10  # the screener's holding window

    def _log_signals(self, fc: dict):
        """Paper-trade every buy signal: enter at the signal's price, exit at its
        target or stop, or after 10 sessions. Scored later by _score_signals."""
        rows = (self.screener.last or {}).get("rows", [])
        now = self.cal.now()
        today = now.date()
        due = self.cal.next_trading_days(today, self.SIGNAL_SESSIONS)[-1].isoformat()
        idx_price = fc.get("spot")
        for r in rows:
            if r.get("signal") not in self.BUY_SIGNALS or not r.get("price") or not idx_price:
                continue
            tgt, stop = r.get("target_10d"), r.get("stop_loss")
            self.store.open_signal(self.m.id, r["symbol"], r["signal"], r.get("score") or 0, now.isoformat(),
                                   today.isoformat(), r["price"], tgt if tgt and tgt == tgt else None,
                                   stop if stop and stop == stop else None, due, self.m.index_symbol, idx_price,
                                   self.screener.cost)

    def _score_signals(self):
        """Close paper trades whose target, stop or time limit was reached. Days
        are checked from the session after entry; if a day touched both the stop
        and the target, the stop is assumed (the conservative reading)."""
        open_ = self.store.open_signals(self.m.id)
        if not open_:
            return
        today = self.cal.now().date()
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "1y"), self.cal.tz)
        idx_close = {d: float(c) for d, c in zip(idx.index.date, idx["close"])}
        for r in open_:
            h = to_tz(self.p.history(self.m.ysym(r["symbol"]), "1d", "1y"), self.cal.tz)
            if h.empty:
                continue
            entry_d = date.fromisoformat(r["entry_date"])
            due_d = date.fromisoformat(r["due_date"])
            done = due_d < today or (due_d == today and not self.cal.is_open())
            window = h[(h.index.date > entry_d) & (h.index.date <= due_d)]
            if today in set(window.index.date) and self.cal.is_open():
                window = window[window.index.date < today]  # today's bar is still forming
            exit_ = None
            for ts, bar in window.iterrows():
                if r["stop"] and bar["low"] <= r["stop"]:
                    exit_ = (ts.date(), min(r["stop"], bar["open"]), "stop")  # a gap down fills at the open
                elif r["target"] and bar["high"] >= r["target"]:
                    exit_ = (ts.date(), max(r["target"], bar["open"]), "target")
                if exit_:
                    break
            if exit_ is None and done and len(window) and window.index[-1].date() == due_d:
                exit_ = (due_d, float(window["close"].iloc[-1]), "time")
            if exit_:
                d, px, outcome = exit_
                self.store.close_signal(r["id"], d.isoformat(), float(px), idx_close.get(d), outcome)

    def _follow_up(self) -> dict:
        """Where every open and recently closed signal stands (see followup.py)."""
        now = self.cal.now()
        since = (now.date() - timedelta(days=followup.KEEP_DAYS)).isoformat()
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "1y"), self.cal.tz)["close"]
        return followup.build(self.store.signals_since(self.m.id, since), self.screener.last, getattr(self.screener, "_prices", None) or {},
                              idx, self.cal, now, self.m.currency_symbol)

    def follow_up(self) -> dict:
        return {"market": self.m.id, **(self.state.get("followup") or {"signals": []}),
                "record": self.store.signal_record(self.m.id)["summary"]}

    def closes(self) -> dict:
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "1y"), self.cal.tz)["close"]
        return {"market": self.m.id, "index_name": self.m.index_name,
                **followup.closes_payload(getattr(self.screener, "_prices", None) or {}, idx, (self.screener.last or {}).get("rows", []))}

    # options desk: paper-trade the top pick, settle at expiry
    OPTION_ENTRY_AFTER = dtime(10, 0)  # skip the noisy first 45 minutes of the session
    OPTION_SETTLE_DELAY = timedelta(minutes=45)  # give the data source time to post the official close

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
        value stays positive after slippage. Held to expiry and settled at the
        index close, as Nifty options are European and cash-settled."""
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

    def _score_option_trades(self):
        open_ = self.store.open_option_trades(self.m.id)
        if not open_:
            return
        now = self.cal.now()
        due = [r for r in open_ if now >= self.cal.session_close(date.fromisoformat(r["expiry"])) + self.OPTION_SETTLE_DELAY]
        if not due:
            return
        idx = to_tz(self.p.history(self.m.index_symbol, "1d", "3mo"), self.cal.tz)
        close_on = {d: float(c) for d, c in zip(idx.index.date, idx["close"])}
        for r in due:
            exp = date.fromisoformat(r["expiry"])
            settle = close_on.get(exp)
            if settle is None:  # the expiry-day bar is missing: wait a few days, then use the last close before it
                before = [d for d in close_on if d <= exp]
                if (now.date() - exp).days < 4 or not before:
                    continue
                settle = close_on[max(before)]
            pnl = self.option_pnl(r["legs"], settle, r["lot_size"], r["cost"] or 0.0)
            self.store.close_option_trade(r["id"], exp.isoformat(), settle, pnl, "win" if pnl > 0 else "loss")

    def _score_predictions(self):
        """Score every logged forecast whose target has passed: ours for the
        main index (daily and intraday) and, for the benchmarked indices, ours
        and every other source's daily forecasts."""
        before = (self.cal.now() - timedelta(minutes=10)).isoformat()
        syms = [self.m.index_symbol] + [s for s in self.benchmarks.symbols() if s != self.m.index_symbol]
        today = self.cal.now().date()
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
                    if len(d) and (t.date() < today or not self.cal.is_open()):
                        self.store.score_prediction(r["id"], float(d["close"].iloc[-1]))
                else:  # the forecast is for the close of the bar that starts at t
                    if bars is None:
                        bars = to_tz(self.p.history(sym, "5m", "60d"), self.cal.tz)
                    b = bars[bars.index == t]
                    if len(b):
                        self.store.score_prediction(r["id"], float(b["close"].iloc[0]))

    # ------------------------------------------------------------------ alerts
    def _run_alerts(self, news: dict, fc: dict, opt: dict | None, new_picks: dict | None = None):
        cands = rules.picks_alerts(new_picks, self.m)
        active = self._active()
        if active:  # price-based alerts only around live trading, so prices are fresh
            cands += rules.index_alerts(fc, self.s, self.m)
            if self.screener.last:
                cands += rules.stock_alerts(self.screener.last, self.s, self.m)
        if self.m.has_options and self.cal.is_open():
            cands += rules.options_alerts(opt, self.s, self.m)
        cands += rules.news_alerts(news, self.s, self.m)
        if self.cal.is_open():
            cands += rules.swing_alerts(self.state.get("swing"), self.m, self.cal.now())
        if self.screener.last:
            cands += rules.review_alerts(self.screener.last, self.s, self.m, self.cal.now())
        now = self.cal.now()
        cands += rules.outage_alerts(self.llm.outages(), self.m, now)
        if self.cal.is_trading_day(now.date()) and now.time() >= self.cal.open:
            cands += followup.alerts(self.state.get("followup"), self.m, now)
        cands += rules.brief_alerts(self.state, self.screener.last, news, self.s, self.m, now)
        since = (now - timedelta(minutes=self.s.alert_cooldown_minutes)).isoformat()
        day_start = datetime.combine(now.date(), dtime(0, 0), self.cal.tz).isoformat()
        for key, kind, title, body, prio, payload in cands:
            once_a_day = kind in ("brief", "system") or key.split(":")[1:2] in (["picks"], ["swing"])
            # one brief, list or swing push a day; an exit is said once
            if self.store.recent_alert(key, "" if kind == "exit" else day_start if once_a_day else since):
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
        tilt = 0.1 * self.news.symbol_sentiment(sym)["score"]
        try:
            fc = COMPUTE.run(self._stock_forecast, hist, vix, tilt, priority=INTERACTIVE)
        except Exception as e:
            log.info("stock forecast %s failed: %s", sym, e)
            fc = {}
        news = [it for it in self.news.snapshot(500)["items"] if sym in (it.get("symbols") or [])][:20]
        out = {
            "symbol": sym, "market": self.m.id, "currency": self.m.currency,
            "fundamentals": {k: v for k, v in fund.items() if k != "longBusinessSummary"},
            "summary": fund.get("longBusinessSummary"), "screen": row, "screen_generated_at": (self.screener.last or {}).get("generated_at"), "forecast": fc,
            # the exchange's own next sessions (holidays skipped), for the forecast's time axis
            "next_sessions": [x.isoformat() for x in self.cal.next_trading_days(hist.index[-1].date(), 15)],
            "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close, "v": r.volume}
                        for ts, r in hist.tail(400).iterrows()],
            "news": news, "news_sentiment": self.news.symbol_sentiment(sym),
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
        sys_prompt = (f"You are {self.m.analyst_role}. Write a crisp, evidence-based report for a swing trader with a "
                      "10-15 trading day horizon and a long-term investor. Prices are in "
                      f"{self.m.currency}. Use the data provided; if you search the web, cite sources. Be explicit about "
                      "uncertainty and never promise returns. Sections: Verdict (Buy/Accumulate/Hold/Reduce/Avoid + "
                      "conviction 1-5), Thesis, Valuation (vs sector and history), Earnings quality & balance sheet, "
                      "Catalysts (next 2-4 weeks, including the next results date), Risks, Technical setup, Trade plan "
                      "(entry zone, target, stop, position sizing note), What would change my mind.")
        payload = {
            "symbol": sym, "market": self.m.name, "currency": self.m.currency, "fundamentals": d["fundamentals"],
            "screener": d["screen"], "model_forecast_by_horizon_days": d["forecast"],
            "recent_headlines": [f"{n['published'][:16]} {n['title']} (sentiment {n['sentiment']:+.2f})" for n in d["news"]],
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
        lines = [f"# {d['symbol']}: {r.get('signal', 'n/a')} (score {r.get('score', 'n/a')})", ""]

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
        if r:
            lines += ["## Trade plan",
                      f"- Entry zone {px(r.get('entry_low'))}–{px(r.get('entry_high'))}, 10-day target "
                      f"{px(r.get('target_10d'))}, stop {px(r.get('stop_loss'))}, reward/risk {r.get('reward_risk') or 0:.1f}"]
        lines += ["", "_Set XAI_API_KEY or ANTHROPIC_API_KEY for a full LLM-written analyst report._"]
        return "\n".join(lines)

    # ------------------------------------------------------------------ summary
    def summary(self) -> dict:
        s = self.state
        return {**self.m.meta(), "open": self.cal.is_open(), "status": s.get("status"),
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
