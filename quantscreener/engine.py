"""The engine: one background loop that refreshes data, models, options,
screener, news and alerts on a market-hours-aware schedule, and keeps the
latest snapshot in memory for the API/dashboard."""
from __future__ import annotations

import logging
import math
import threading
import time
import traceback
from datetime import datetime, timedelta

import pandas as pd

from . import alerts as rules
from .config import get_settings
from .data import get_provider
from .data.base import IST, MARKET_CLOSE, is_market_open, next_weekly_expiry, now_ist
from .equity.screener import Screener
from .features import daily_features
from .llm.client import LLM
from .models.forecaster import MultiHorizonForecaster
from .models.nifty import NiftyService
from .news.engine import NewsEngine
from .notify.channels import Notifier
from .options.strategies import rank_strategies
from .storage import Store
from .universe import GLOBAL_CUES, INDIA_VIX, NIFTY_INDEX, BANKNIFTY_INDEX

log = logging.getLogger(__name__)

DISCLAIMER = ("Model output for research and education. Not investment advice; QuantScreener is not a "
              "SEBI-registered adviser. Forecasts are probabilistic and can be wrong; size positions accordingly.")


class Engine:
    def __init__(self, settings=None, provider=None):
        self.s = settings or get_settings()
        self.p = provider or get_provider()
        self.store = Store(self.s.db_path)
        self.llm = LLM(self.s)
        self.notifier = Notifier(self.s)
        self.news = NewsEngine(self.s, self.llm, self.store, synthetic=self.s.synthetic)
        self.nifty = NiftyService(self.p, self.s)
        self.screener = Screener(self.p, self.s)
        self.state: dict = {"status": "starting"}
        self._stock_cache: dict[str, tuple[float, dict]] = {}
        self._stop = threading.Event()
        self._last = {"screener": 0.0, "backtest": 0.0}
        self._cycle_lock = threading.Lock()

    # ------------------------------------------------------------------
    def start(self):
        threading.Thread(target=self._loop, name="engine", daemon=True).start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.cycle()
            except Exception:
                log.error("cycle failed:\n%s", traceback.format_exc())
                self.state["last_error"] = traceback.format_exc(limit=3)
            wait = self.s.refresh_seconds if is_market_open() else self.s.offhours_refresh_seconds
            self.state["next_refresh"] = (now_ist() + timedelta(seconds=wait)).isoformat()
            self._stop.wait(wait)

    def cycle(self) -> dict:
        with self._cycle_lock:
            t0 = time.time()
            now = now_ist()
            self.state["status"] = "refreshing"
            news = self.news.refresh()
            self.nifty.train()
            fc = self.nifty.forecast(news["sentiment"]["score"])
            opt = self._options(fc)
            cues = self._cues()
            flows = self._safe(self.p.institutional_flows)
            if time.time() - self._last["screener"] > self.s.screener_refresh_seconds or self.screener.last is None:
                self.screener.run({**fc["daily"], "spot": fc.get("spot")} if fc.get("daily") else None)
                self._last["screener"] = time.time()
            if time.time() - self._last["backtest"] > 24 * 3600:
                threading.Thread(target=self._backtests, daemon=True).start()
                self._last["backtest"] = time.time()
            self._log_predictions(fc)
            self._score_predictions()
            self.state.update({
                "status": "ok", "updated_at": now.isoformat(), "cycle_seconds": round(time.time() - t0, 2),
                "market_open": is_market_open(), "data_mode": self.p.name,
                "forecast": fc, "options": opt, "cues": cues, "flows": flows,
                "llm": {"grok": self.llm.has_grok, "claude": self.llm.has_claude, "last_error": self.llm.last_error},
                "channels": self.notifier.channels, "disclaimer": DISCLAIMER,
            })
            self._run_alerts(news, fc, opt)
            self.notifier.broadcast("update", {"updated_at": now.isoformat()})
            return self.state

    def _backtests(self):
        try:
            self.state["backtests"] = {"nifty": self.nifty.run_backtests(), "screener": self.screener.run_backtest()}
            self.store.put("backtests", self.state["backtests"])
        except Exception:
            log.error("backtests failed:\n%s", traceback.format_exc())

    @staticmethod
    def _safe(fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            log.info("%s failed: %s", getattr(fn, "__name__", fn), e)
            return None

    # ------------------------------------------------------------------
    def _cues(self) -> list[dict]:
        out = []
        syms = {"Nifty 50": NIFTY_INDEX, "Bank Nifty": BANKNIFTY_INDEX, "India VIX": INDIA_VIX}
        if not self.s.synthetic:
            syms.update(GLOBAL_CUES)
        for name, sym in syms.items():
            q = self._safe(self.p.quote, sym)
            if q:
                out.append({"name": name, "symbol": sym, "price": q.price, "change_pct": q.change_pct,
                            "ts": q.ts.isoformat()})
        return out

    def _options(self, fc: dict) -> dict | None:
        chain = self._safe(self.p.option_chain, "NIFTY")
        if not chain or not fc.get("daily"):
            return None
        now = now_ist()
        try:
            exp = datetime.strptime(chain["expiry"], "%d-%b-%Y").date()
        except (TypeError, ValueError):
            exp = next_weekly_expiry(now.date(), self.s.weekly_expiry_weekday)
        exp_close = datetime.combine(exp, MARKET_CLOSE, IST)
        t_years = max((exp_close - now).total_seconds(), 1800) / (365 * 86400)
        path = fc["daily"]["path"]
        pt = next((p for p in path if p["date"] == exp.isoformat()), None)
        if pt is None:  # expiry beyond the daily path: scale the last point
            pt = path[-1]
        q = {0.05: pt["q05"], 0.25: pt["q25"], 0.5: pt["q50"], 0.75: pt["q75"], 0.95: pt["q95"]}
        # Re-centre on the live chain spot, then on the forward: option prices are
        # fair against S*e^(rT), so a forecast with no view must land on the
        # forward or the ranking would mistake cost-of-carry for an edge in puts.
        base = fc.get("spot") or chain["spot"]
        carry = math.exp(self.s.risk_free_rate * t_years)
        q = {k: v * chain["spot"] / base * carry for k, v in q.items()}
        res = rank_strategies(chain, q, self.s.nifty_lot_size, t_years)
        res["expiry_forecast"] = {"date": exp.isoformat(), **{f"q{int(k*100):02d}": v for k, v in q.items()}}
        res["chain"] = [r for r in chain["rows"] if abs(r["strike"] - chain["spot"]) <= 800]
        return res

    # ------------------------------------------------------------------
    def _log_predictions(self, fc: dict):
        made = now_ist().isoformat()
        spot = fc.get("spot")
        if not spot:
            return
        for p in (fc.get("daily") or {}).get("path", [])[:5]:
            target = datetime.fromtimestamp(p["t"], IST).isoformat()
            self.store.log_prediction(made, target, NIFTY_INDEX, "daily", spot, p, p["p_up"])
        intr = (fc.get("intraday") or {}).get("path", [])
        for k in (11, 74):  # ~1 hour and ~1 session ahead
            if len(intr) > k:
                p = intr[k]
                target = datetime.fromtimestamp(p["t"], IST).isoformat()
                pu = fc["intraday"]["horizons"].get("12" if k == 11 else "75", {}).get("p_up", 0.5)
                self.store.log_prediction(made, target, NIFTY_INDEX, f"intraday_{k + 1}bars", spot, p, pu)

    def _score_predictions(self):
        pend = self.store.pending_predictions((now_ist() - timedelta(minutes=10)).isoformat())
        if not pend:
            return
        bars = self.p.history(NIFTY_INDEX, "5m", "60d")
        daily = self.p.history(NIFTY_INDEX, "1d", "1y")
        for r in pend:
            t = pd.Timestamp(r["target"])
            if r["horizon"] == "daily":
                d = daily[daily.index.date == t.date()]
                if len(d) and (t.date() < now_ist().date() or not is_market_open()):
                    self.store.score_prediction(r["id"], float(d["close"].iloc[-1]))
            else:
                b = bars[(bars.index >= t - pd.Timedelta(minutes=5)) & (bars.index <= t + pd.Timedelta(minutes=5))]
                if len(b):
                    self.store.score_prediction(r["id"], float(b["close"].iloc[0]))

    # ------------------------------------------------------------------
    def _run_alerts(self, news: dict, fc: dict, opt: dict | None):
        cands = []
        cands += rules.nifty_alerts(fc, self.s)
        cands += rules.options_alerts(opt, self.s) if is_market_open() else []
        cands += rules.news_alerts(news, self.s)
        if self.screener.last:
            cands += rules.stock_alerts(self.screener.last, self.s)
        since = (now_ist() - timedelta(minutes=self.s.alert_cooldown_minutes)).isoformat()
        for key, kind, title, body, prio, payload in cands:
            if self.store.recent_alert(key, since):
                continue
            body = body + "\n— model output, not investment advice."
            delivered = self.notifier.send(title, body, prio, tags=[kind], payload=payload)
            self.store.save_alert({"created": now_ist().isoformat(), "kind": kind, "key": key, "title": title,
                                   "body": body, "payload": payload}, delivered)

    # ------------------------------------------------------------------
    def stock_detail(self, sym: str) -> dict:
        sym = sym.upper()
        hit = self._stock_cache.get(sym)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        hist = self.p.history(sym, "1d", "5y")
        if hist.empty:
            return {"error": f"no data for {sym}"}
        fund = self.p.fundamentals(sym)
        row = next((r for r in (self.screener.last or {}).get("rows", []) if r["symbol"] == sym), None)
        vix = self.p.history(INDIA_VIX, "1d", "5y")["close"]
        f = daily_features(hist, vix)
        vix_al = NiftyService._align_daily(vix, hist.index)
        fc = {}
        try:
            m = MultiHorizonForecaster([1, 2, 5, 10, 15], 250, 20, max_iter=80).fit(f, hist["close"], vix_al)
            pred = m.predict_last(f, hist["close"], vix_al, 0.1 * self.news.symbol_sentiment(sym)["score"])
            fc = {str(h): {"p_up": d["p_up"], **{f"q{int(q*100):02d}": v for q, v in d["q"].items()},
                           "shrink": d["metrics"]["shrink"], "val_hit_rate": d["metrics"]["val_hit_rate"]}
                  for h, d in pred.items()}
        except Exception as e:
            log.info("stock forecast %s failed: %s", sym, e)
        news = [it for it in self.news.snapshot(500)["items"] if sym in (it.get("symbols") or [])][:20]
        out = {
            "symbol": sym, "fundamentals": {k: v for k, v in fund.items() if k != "longBusinessSummary"},
            "summary": fund.get("longBusinessSummary"), "screen": row, "forecast": fc,
            "history": [{"t": int(ts.timestamp()), "o": r.open, "h": r.high, "l": r.low, "c": r.close, "v": r.volume}
                        for ts, r in hist.tail(400).iterrows()],
            "news": news, "news_sentiment": self.news.symbol_sentiment(sym),
            "report": self.store.get(f"report:{sym}"),
        }
        self._stock_cache[sym] = (time.time(), out)
        return out

    def analyst_report(self, sym: str) -> dict:
        d = self.stock_detail(sym)
        if "error" in d:
            return d
        sys_prompt = ("You are a top-ranked Indian equity research analyst. Write a crisp, evidence-based report "
                      "for a swing trader with a 10-15 trading day horizon and a long-term investor. Use the data "
                      "provided; if you search the web, cite sources. Be explicit about uncertainty and never "
                      "promise returns. Sections: Verdict (Buy/Accumulate/Hold/Reduce/Avoid + conviction 1-5), "
                      "Thesis, Valuation (vs sector and history), Earnings quality & balance sheet, Catalysts "
                      "(next 2-4 weeks), Risks, Technical setup, Trade plan (entry zone, target, stop, position "
                      "sizing note), What would change my mind.")
        fund = d["fundamentals"]
        payload = {
            "symbol": sym, "fundamentals": fund, "screener": d["screen"], "model_forecast_by_horizon_days": d["forecast"],
            "recent_headlines": [f"{n['published'][:16]} {n['title']} (sentiment {n['sentiment']:+.2f})" for n in d["news"]],
            "nifty_outlook": (self.state.get("forecast") or {}).get("headline"),
            "price_last_60d": [round(x["c"], 2) for x in d["history"][-60:]],
        }
        import json
        text, by = self.llm.analyst(sys_prompt, "Data (JSON):\n" + json.dumps(payload, default=str)[:60000])
        if not text:
            text, by = self._rule_report(d), "rules"
        rep = {"symbol": sym, "generated_at": now_ist().isoformat(), "by": by, "text": text}
        self.store.put(f"report:{sym}", rep)
        if sym in self._stock_cache:
            self._stock_cache[sym][1]["report"] = rep
        return rep

    @staticmethod
    def _rule_report(d: dict) -> str:
        r, f, fc = d.get("screen") or {}, d["fundamentals"], d.get("forecast") or {}
        lines = [f"# {d['symbol']}: {r.get('signal', 'n/a')} (score {r.get('score', 'n/a')})", ""]
        def pct(x):
            return "n/a" if x is None else f"{100 * x:.1f}%"
        lines += [
            "## Valuation",
            f"- P/E {f.get('trailingPE', 'n/a')} vs sector median {r.get('sector_pe', 'n/a')}; P/B {f.get('priceToBook', 'n/a')}",
            f"- Blended fair value {r.get('fair_value', 'n/a')} → upside {r.get('upside_pct', 'n/a')}%",
            f"- Analyst mean target {f.get('targetMeanPrice', 'n/a')} from {f.get('numberOfAnalystOpinions', 'n/a')} analysts",
            "## Quality",
            f"- ROE {pct(f.get('returnOnEquity'))}, net margin {pct(f.get('profitMargins'))}, D/E {f.get('debtToEquity', 'n/a')}",
            f"- Earnings growth {pct(f.get('earningsGrowth'))}, revenue growth {pct(f.get('revenueGrowth'))}",
            "## Model forecast",
        ]
        for h in ("5", "10", "15"):
            if h in fc:
                x = fc[h]
                lines.append(f"- {h}d: median {x['q50']:.1f} (90% {x['q05']:.1f}–{x['q95']:.1f}), P(up) {100 * x['p_up']:.0f}%"
                             f"{' — no validated edge, treat as a range only' if x['shrink'] == 0 else ''}")
        if r:
            lines += ["## Trade plan",
                      f"- Entry zone {r.get('entry_low', 0):.1f}–{r.get('entry_high', 0):.1f}, 10-day target "
                      f"{r.get('target_10d', 0):.1f}, stop {r.get('stop_loss', 0):.1f}, reward/risk {r.get('reward_risk') or 0:.1f}"]
        lines += ["", "_Set XAI_API_KEY or ANTHROPIC_API_KEY for a full LLM-written analyst report._"]
        return "\n".join(lines)
