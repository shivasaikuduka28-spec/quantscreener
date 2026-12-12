"""Equity research engine, one instance per market (Nifty 50 stocks, US large
caps): valuation, quality, momentum and a cross-sectional machine-learned
10/15-day return forecast, combined into a 0-100 score with an entry zone,
target and stop for every stock in the universe, plus a flag when results
(earnings) fall inside the holding window.

The ML component is a *panel* model: one gradient-boosted model trained on
every stock's history at once, predicting each stock's forward return relative
to the universe average, in volatility units. Pooling gives far more data than
per-stock models and focuses on what matters for stock picking: which names
beat the others.
"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from ..compute import COMPUTE
from ..data.base import to_tz
from ..features import _common, atr
from . import review

log = logging.getLogger(__name__)

HORIZONS = (10, 15)
FACTOR_H = 21  # the classic factor portfolios rebalance monthly
COST_ROUND_TRIP = 0.0025  # India default; each market sets its own (Market.cost_round_trip)


def stock_features(df: pd.DataFrame, mkt: pd.Series) -> pd.DataFrame:
    f = _common(df, lags=[1, 5, 10, 20, 60, 120], vol_windows=[20, 60])
    c = df["close"]
    f["mom_12_1"] = np.log(c.shift(20) / c.shift(250))
    f["hi52_dist"] = np.log(c / c.rolling(250).max())
    f["sma200_dist"] = np.log(c / c.rolling(200).mean())
    m = mkt.reindex(df.index).ffill()
    mr = np.log(m).diff()
    sr = np.log(c).diff()
    f["rel_20"] = np.log(c / c.shift(20)) - np.log(m / m.shift(20))
    f["rel_60"] = np.log(c / c.shift(60)) - np.log(m / m.shift(60))
    cov = sr.rolling(120).cov(mr)
    f["beta_120"] = cov / mr.rolling(120).var()
    f["mkt_ret_20"] = np.log(m / m.shift(20))
    return f.replace([np.inf, -np.inf], np.nan)


def _pct_rank(s: pd.Series, higher_better: bool = True) -> pd.Series:
    r = s.rank(pct=True, ascending=higher_better)
    return r.fillna(0.5)


class Screener:
    def __init__(self, provider, settings, market):
        self.p = provider
        self.s = settings
        self.m = market
        self.universe = dict(market.universe)
        self.cost = market.cost_round_trip
        self.model: HistGradientBoostingRegressor | None = None
        self.model_meta: dict = {}
        self.last: dict | None = None
        self.backtest: dict | None = None
        self.shocks: dict = {}
        self.reviews_source = None  # callable(symbols, now) -> {symbol: review}, set by the engine
        self.implied_source = None  # callable(symbols) -> {symbol: {"iv", "date", "source"}}, set by the engine
        self._reviews: dict = {}
        self._stage = None

    # -------------------------------------------------------------
    def load(self):
        """Prices and fundamentals for the whole universe (network I/O, so the
        engine calls this on its own thread before the fit)."""
        tz = self.m.cal.tz

        def one(sym):
            try:
                y = self.m.ysym(sym)
                return sym, to_tz(self.p.history(y, "1d", "5y"), tz), self.p.fundamentals(y)
            except Exception as e:
                log.warning("load %s failed: %s", sym, e)
                return sym, None, {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            res = list(ex.map(one, self.universe))
        mkt = to_tz(self.p.history(self.m.index_symbol, "1d", "5y"), tz)["close"]
        prices = {s: h for s, h, _ in res if h is not None and len(h) > 300}
        funds = {s: f for s, _, f in res}
        return prices, funds, mkt

    def _panel(self, prices: dict[str, pd.DataFrame], mkt: pd.Series):
        frames = []
        for sym, df in prices.items():
            df = df.copy()
            df.index = df.index.normalize()
            df = df[~df.index.duplicated(keep="last")]  # a live bar stamped mid-session next to the day's bar
            m = mkt.copy()
            m.index = m.index.normalize()
            m = m[~m.index.duplicated(keep="last")]
            f = stock_features(df, m)
            vol = np.log(df["close"]).diff().rolling(20).std()
            for h in HORIZONS:
                f[f"y{h}"] = np.log(df["close"].shift(-h) / df["close"]) / (vol * math.sqrt(h))
                f[f"raw{h}"] = np.log(df["close"].shift(-h) / df["close"])
            f[f"raw{FACTOR_H}"] = np.log(df["close"].shift(-FACTOR_H) / df["close"])  # factor sleeves (monthly)
            f["vol20"] = vol
            f["sym"] = sym
            frames.append(f)
        panel = pd.concat(frames)
        panel.index.name = "date"
        for h in HORIZONS:  # cross-sectional demeaning: relative performance
            panel[f"y{h}"] = panel[f"y{h}"] - panel.groupby(level=0)[f"y{h}"].transform("mean")
            panel[f"y{h}"] = panel[f"y{h}"].clip(-4, 4)
        return panel

    @property
    def feat_cols(self):
        return self.model_meta.get("features", [])

    def _fit(self, panel: pd.DataFrame, end_date=None, h: int = 10):
        cols = [c for c in panel.columns if not c.startswith(("y", "raw")) and c not in ("sym", "vol20")]
        data = panel if end_date is None else panel[panel.index < end_date]
        data = data.dropna(subset=[f"y{h}"])
        dates = np.sort(data.index.unique())
        if len(dates) < 300:
            return None, None
        cut = dates[int(len(dates) * 0.8)]
        purge = dates[max(0, int(len(dates) * 0.8) - h)]
        tr, va = data[data.index < purge], data[data.index >= cut]
        COMPUTE.service()
        mdl = HistGradientBoostingRegressor(max_depth=4, learning_rate=0.04, max_iter=300,
                                            min_samples_leaf=200, l2_regularization=2.0, random_state=3)
        mdl.fit(tr[cols], tr[f"y{h}"])
        pv = mdl.predict(va[cols])
        ic_by_day = pd.DataFrame({"p": pv, "y": va[f"y{h}"].to_numpy()}, index=va.index).groupby(level=0).apply(
            lambda g: g["p"].corr(g["y"], method="spearman") if len(g) > 5 else np.nan)
        ic = float(ic_by_day.mean())
        shrink = float(np.clip(ic / 0.05, 0, 1))  # full weight only at IC >= 0.05
        COMPUTE.service()
        mdl_full = HistGradientBoostingRegressor(max_depth=4, learning_rate=0.04, max_iter=300,
                                                 min_samples_leaf=200, l2_regularization=2.0, random_state=3)
        mdl_full.fit(data[cols], data[f"y{h}"])
        return mdl_full, {"features": cols, "val_ic": ic, "val_ic_t": float(ic / (ic_by_day.std() / math.sqrt(ic_by_day.count())) if ic_by_day.std() > 0 else 0),
                          "shrink": shrink, "train_rows": int(len(tr)), "horizon": h}

    # -------------------------------------------------------------
    def run(self, index_daily_forecast: dict | None = None, data=None) -> dict:
        prices, funds, mkt = data or self.load()
        if not prices:
            return {"error": "no price data"}
        panel = self._panel(prices, mkt)
        models = {}
        for h in HORIZONS:
            m, meta = self._fit(panel, h=h)
            if m is not None:
                models[h] = (m, meta)
        if 10 in models:
            self.model, self.model_meta = models[10]
        latest = panel.groupby("sym").tail(1).set_index("sym")
        df = pd.DataFrame(index=list(prices))
        df["sector"] = [self.universe.get(s, "Other") for s in df.index]
        # India: large / mid / small cap, each ranked against itself (None elsewhere)
        df["segment"] = [self.m.segments.get(s) for s in df.index] if self.m.segments else None
        df["price"] = [float(prices[s]["close"].iloc[-1]) for s in df.index]
        df["atr"] = [float(atr(prices[s]).iloc[-1]) for s in df.index]
        df["vol20"] = latest["vol20"].reindex(df.index)
        for k in ("ret_20", "ret_60", "ret_120", "mom_12_1", "rsi", "sma200_dist", "hi52_dist", "rel_60"):
            df[k] = latest[k].reindex(df.index)
        df["rsi"] = (df["rsi"] + 0.5) * 100
        # market expectation for the horizon (absolute); stock alpha comes from the panel model
        mkt_ret = {h: 0.0 for h in HORIZONS}
        if index_daily_forecast:
            path = index_daily_forecast.get("path", [])
            base = index_daily_forecast.get("spot") or index_daily_forecast.get("base_close")
            if path and base:
                mkt_ret[10] = math.log(path[min(9, len(path) - 1)]["q50"] / base)
                mkt_ret[15] = mkt_ret[10] * 1.5  # beyond the daily path, scale the drift
        for h, (m, meta) in models.items():
            X = latest.reindex(df.index)[meta["features"]]
            pred_sig = m.predict(X) * meta["shrink"]
            sig_h = df["vol20"] * math.sqrt(h)
            beta = latest["beta_120"].reindex(df.index).fillna(1.0).clip(0.3, 2.0)
            df[f"pred_ret_{h}d"] = pred_sig * sig_h + beta * mkt_ret[h]
            df[f"p_up_{h}d"] = 1 / (1 + np.exp(-1.7 * (df[f"pred_ret_{h}d"] / sig_h)))  # logistic approx to normal CDF
            df[f"low_{h}d"] = df["price"] * np.exp(df[f"pred_ret_{h}d"] - 1.645 * sig_h)
            df[f"high_{h}d"] = df["price"] * np.exp(df[f"pred_ret_{h}d"] + 1.645 * sig_h)
        self.shocks = review.detect_shocks(prices, mkt)
        self._stage = (df.copy(), funds, prices, models)
        out = self._finish()
        self._prices, self._panel_cache = prices, panel
        return out

    def reapply_reviews(self) -> dict | None:
        """Redo valuation, scores and plans with the latest reviews (cheap: no
        refitting), after the reviewer has written new ones."""
        return self._finish() if self._stage is not None else self.last

    def _finish(self) -> dict:
        df, funds, prices, models = self._stage
        df = df.copy()
        self._valuation(df, funds)
        self._earnings(df, funds)
        self._score(df, models[10][1]["shrink"] if 10 in models else 0.0)
        self._plans(df, prices)
        self._benchmarks(df, funds)
        rows = df.sort_values("score", ascending=False).reset_index(names="symbol")
        out = {
            "generated_at": self.m.cal.now().isoformat(),
            "market": self.m.id, "universe_name": self.m.universe_name, "currency": self.m.currency,
            "cost_round_trip": self.cost,
            "data_source": self.p.name,
            "model": {h: meta for h, (_, meta) in models.items()},
            "shocks": self.shocks,
            "rows": _records(rows),
        }
        recs = {r["symbol"]: r for r in out["rows"]}
        for sym, rev in self._reviews.items():
            if sym in recs:
                recs[sym]["review"] = {k: v for k, v in rev.items() if k not in ("shock_sig", "news_sig")}
        for sym, sh in self.shocks.items():
            if sym in recs:
                recs[sym]["shock"] = sh
        self.last = out
        return out

    # -------------------------------------------------------------
    def _valuation(self, df: pd.DataFrame, funds: dict[str, dict]):
        get = lambda k: pd.Series({s: (funds.get(s) or {}).get(k) for s in df.index}, dtype=float)
        df["pe"] = get("trailingPE")
        df["fwd_pe"] = get("forwardPE")
        df["pb"] = get("priceToBook")
        df["roe"] = get("returnOnEquity")
        df["de"] = get("debtToEquity")
        df["eps_growth"] = get("earningsGrowth")
        df["rev_growth"] = get("revenueGrowth")
        df["margin"] = get("profitMargins")
        df["div_yield"] = get("dividendYield")
        df["analyst_target"] = get("targetMeanPrice")
        df["fundamentals_as_of"] = pd.Series({s: (funds.get(s) or {}).get("_as_of") for s in df.index}, dtype=object)
        n_analysts = get("numberOfAnalystOpinions")
        df["name"] = [(funds.get(s) or {}).get("longName") or self.m.names.get(s, s) for s in df.index]
        eps = get("trailingEps")
        feps = get("forwardEps")
        sector_pe = df.groupby("sector")["pe"].transform(lambda x: x[(x > 0) & (x < 150)].median())
        sector_pe = sector_pe.fillna(df["pe"][(df["pe"] > 0) & (df["pe"] < 150)].median())
        df["sector_pe"] = sector_pe
        g = df["eps_growth"].clip(-0.2, 0.4).fillna(0.1)
        # fair value candidates
        fv_sector = (feps.where(feps > 0, eps) * sector_pe).where(eps > 0)
        fair_pe_growth = (8.5 + 100 * g.clip(0, 0.35) * 0.9).clip(8, 45)  # Graham-style growth multiple
        fv_growth = (eps * fair_pe_growth).where(eps > 0)
        fv_analyst = df["analyst_target"].where(n_analysts >= 3)
        fv = pd.concat([fv_sector, fv_growth, fv_analyst, fv_analyst], axis=1)  # analysts weighted 2x
        df["n_analysts"] = n_analysts
        df["fv_sector"], df["fv_growth"] = fv_sector, fv_growth
        df["fair_value_base"] = fv.median(axis=1, skipna=True)
        ex = pd.concat([fv_sector, fv_growth], axis=1).median(axis=1, skipna=True)
        # The base value moves only with reported numbers and the consensus
        # target. A recent shock or a news review adjusts it (see review.py).
        now = self.m.cal.now()
        self._reviews = self.reviews_source(list(df.index), now) if self.reviews_source else {}
        res = {}
        for sym in df.index:
            nan = lambda x: None if x is None or pd.isna(x) else float(x)
            res[sym] = review.apply(nan(df.at[sym, "fair_value_base"]), nan(df.at[sym, "analyst_target"]),
                                    nan(ex.get(sym)), self.shocks.get(sym), self._reviews.get(sym))
        for k in ("fair_value", "valuation_status", "valuation_flag", "valuation_adj_pct", "valuation_note"):
            df[k] = [res[sym][k] for sym in df.index]
        df["fair_value"] = df["fair_value"].astype(float)
        df["upside_pct"] = 100 * (df["fair_value"] / df["price"] - 1)
        df["analyst_upside_pct"] = 100 * (df["analyst_target"] / df["price"] - 1)

    def _benchmarks(self, df: pd.DataFrame, funds: dict[str, dict]):
        """Other views of each stock, shown to the right of ours: the Street's
        consensus (target, range and rating, via Yahoo) and the 10-session
        range the stock's options imply."""
        from ..benchmarks import street_label
        get = lambda k: pd.Series({s: (funds.get(s) or {}).get(k) for s in df.index}, dtype=float)
        df["street_target"] = get("targetMeanPrice")
        df["street_low"], df["street_high"] = get("targetLowPrice"), get("targetHighPrice")
        df["street_n"] = get("numberOfAnalystOpinions")
        df["street_upside_pct"] = 100 * (df["street_target"] / df["price"] - 1)
        rec = get("recommendationMean")
        df["street_rating"] = rec
        df["street_label"] = [street_label(x) if pd.notna(x) else None for x in rec]
        ivs = self.implied_source(list(df.index)) if self.implied_source else {}
        df["opt_iv"] = [float((ivs.get(s) or {}).get("iv") or np.nan) for s in df.index]
        df["opt_iv_date"] = [(ivs.get(s) or {}).get("date") for s in df.index]
        sig = df["opt_iv"] * math.sqrt(10 / self.m.days_per_year)
        df["opt_low_10d"] = df["price"] * np.exp(-1.645 * sig)
        df["opt_high_10d"] = df["price"] * np.exp(1.645 * sig)
        df["opt_move_10d_pct"] = 100 * sig  # one standard deviation

    def _earnings(self, df: pd.DataFrame, funds: dict[str, dict]):
        """Next results date and the trading sessions before it (0 = the report
        lands on the current or next session). A report inside the 10-15 session
        holding window is a gap risk that the price model can't see."""
        cal = self.m.cal
        today = cal.now().date()
        upcoming = cal.next_trading_days(today, 40, include_start=True)
        dates, sessions = [], []
        for s in df.index:
            f = funds.get(s) or {}
            ds = []
            for k in ("earningsTimestampStart", "earningsTimestamp", "earningsTimestampEnd"):
                try:
                    if f.get(k):
                        ds.append(pd.Timestamp(int(f[k]), unit="s", tz="UTC").tz_convert(cal.tz).date())
                except (TypeError, ValueError, OverflowError):
                    pass
            ds = [d for d in ds if d >= today]
            if not ds or min(ds) > upcoming[-1]:
                dates.append(min(ds).isoformat() if ds else None), sessions.append(None)
                continue
            d = min(ds)
            dates.append(d.isoformat()), sessions.append(sum(1 for x in upcoming if x < d))
        df["earnings_date"] = dates
        df["earnings_in_sessions"] = sessions

    def _score(self, df: pd.DataFrame, ml_skill: float = 1.0):
        seg = df["segment"] if "segment" in df and df["segment"].notna().any() else None

        def _pr(x, higher_better: bool = True):
            """Percentile rank, within the stock's segment where there are segments
            (a small cap is compared with small caps, not with Reliance)."""
            if seg is None:
                return _pct_rank(x, higher_better)
            return x.groupby(seg).rank(pct=True, ascending=higher_better).fillna(0.5)
        value = (0.5 * _pr(df["upside_pct"]) + 0.25 * _pr(df["pe"] / df["sector_pe"], False)
                 + 0.25 * _pr(df["pb"], False))
        quality = (0.35 * _pr(df["roe"]) + 0.25 * _pr(df["margin"]) + 0.2 * _pr(df["de"], False)
                   + 0.2 * _pr(df["eps_growth"]))
        momentum = 0.4 * _pr(df["mom_12_1"]) + 0.3 * _pr(df["rel_60"]) + 0.3 * _pr(df["sma200_dist"])
        ml = _pr(df.get("pred_ret_10d", pd.Series(0, index=df.index)))
        df["score_value"] = (100 * value).round(1)
        df["score_quality"] = (100 * quality).round(1)
        df["score_momentum"] = (100 * momentum).round(1)
        df["score_ml"] = (100 * ml).round(1)
        # The ML leg only earns its 30% weight in proportion to validated skill
        # (out-of-sample IC); the rest is redistributed to the other factors.
        w_ml = 0.3 * float(np.clip(ml_skill, 0, 1))
        k = (1 - w_ml) / 0.7
        df["score"] = (100 * (k * (0.3 * value + 0.2 * quality + 0.2 * momentum) + w_ml * ml)).round(1)
        df.attrs["ml_weight"] = w_ml
        overbought = df["rsi"] > 75
        def tag(r):
            flag = r.get("valuation_flag")
            if flag == "unexplained_shock" and r.score > 35:
                return "Hold / watch"  # until the news behind the move has been checked
            if flag == "structural_hit" and r.score > 35:
                return "Hold / watch"
            if r.score >= 75 and r.get("pred_ret_10d", 0) > 0 and (r.upside_pct or 0) > 10 and not overbought[r.name]:
                return "Strong buy candidate"
            if r.score >= 65 and r.get("pred_ret_10d", 0) > 0:
                return "Buy candidate"
            if r.score <= 35:
                return "Avoid"
            return "Hold / watch"
        df["signal"] = [tag(r) for _, r in df.iterrows()]

    def _plans(self, df: pd.DataFrame, prices: dict[str, pd.DataFrame]):
        zl, zh, tg, st = [], [], [], []
        for s, r in df.iterrows():
            c = prices[s]["close"]
            ema20 = float(c.ewm(span=20, adjust=False).mean().iloc[-1])
            a = r["atr"]
            hi = r["price"]
            lo = max(min(ema20, r["price"] - 0.5 * a), r["price"] - 1.5 * a)
            swing_low = float(prices[s]["low"].tail(20).min())
            stop = max(min(lo - 1.5 * a, swing_low - 0.25 * a), r["price"] * 0.85)
            tgt = r["price"] * math.exp(max(r.get("pred_ret_10d", 0), 0) + 1.0 * r["vol20"] * math.sqrt(10)) if pd.notna(r["vol20"]) else np.nan
            zl.append(lo), zh.append(hi), tg.append(tgt), st.append(stop)
        df["entry_low"], df["entry_high"], df["target_10d"], df["stop_loss"] = zl, zh, tg, st
        df["reward_risk"] = (df["target_10d"] - df["price"]) / (df["price"] - df["stop_loss"]).replace(0, np.nan)

    # -------------------------------------------------------------
    def run_backtest(self, top_n: int = 5, h: int = 10, retrain_every: int = 63, data=None) -> dict:
        """Walk-forward test of the ML ranking: every h days buy the top_n
        predicted stocks, hold h days, pay costs. Fundamentals are not
        point-in-time on free data, so only the price-based ML component is
        tested here; that limitation is reported in the result."""
        if data is not None:  # fresh data from the caller (the daily re-run)
            prices, _, mkt = data
            self._panel_cache = self._panel(prices, mkt)
        elif getattr(self, "_panel_cache", None) is None:
            prices, _, mkt = self.load()
            self._panel_cache = self._panel(prices, mkt)
        panel = self._panel_cache
        dates = np.sort(panel.index.unique())
        start_i = int(len(dates) * 0.4)
        model, meta, trained_i = None, None, -10**9
        rets, bench, hits, picks_log = [], [], [], []
        for i in range(start_i, len(dates) - h, h):
            COMPUTE.service()
            d = dates[i]
            if i - trained_i >= retrain_every:
                model, meta = self._fit(panel, end_date=dates[i - h], h=h)
                trained_i = i
            if model is None:
                continue
            day = panel.loc[[d]].dropna(subset=[f"raw{h}"])
            if len(day) < top_n * 2:
                continue
            pred = model.predict(day[meta["features"]])
            day = day.assign(pred=pred).sort_values("pred", ascending=False)
            top = day.head(top_n)
            r = float(np.expm1(top[f"raw{h}"]).mean()) - self.cost
            b = float(np.expm1(day[f"raw{h}"]).mean())
            rets.append(r), bench.append(b), hits.append(float((top[f"raw{h}"] > day[f"raw{h}"].median()).mean()))
            picks_log.append({"date": str(pd.Timestamp(d).date()), "picks": list(top["sym"]), "ret": r, "bench": b})
        if not rets:
            return {"error": "not enough history"}
        rets, bench = np.array(rets), np.array(bench)
        years = len(rets) * h / self.m.days_per_year
        eq, beq = np.cumprod(1 + rets), np.cumprod(1 + bench)
        res = {
            "horizon_days": h, "top_n": top_n, "periods": int(len(rets)),
            "start": picks_log[0]["date"], "end": picks_log[-1]["date"],
            "strategy_cagr": float(eq[-1] ** (1 / years) - 1), "benchmark_cagr": float(beq[-1] ** (1 / years) - 1),
            "strategy_sharpe": float(rets.mean() / rets.std() * math.sqrt(self.m.days_per_year / h)) if rets.std() else 0,
            "benchmark_sharpe": float(bench.mean() / bench.std() * math.sqrt(self.m.days_per_year / h)) if bench.std() else 0,
            "win_rate_vs_benchmark": float((rets > bench).mean()),
            "pick_beats_median_rate": float(np.mean(hits)),
            "max_drawdown": float((eq / np.maximum.accumulate(eq) - 1).min()),
            "cost_round_trip": self.cost, "market": self.m.id, "universe_name": self.m.universe_name,
            "equity_curve": [{"date": p["date"], "strategy": float(e), "benchmark": float(b)} for p, e, b in zip(picks_log, eq, beq)],
            "recent_picks": picks_log[-5:],
            "note": "Tests the price/ML ranking only (fundamentals on free data are not point-in-time). "
                    "Equal-weight universe is the benchmark. Past performance does not guarantee future results.",
        }
        res["factor_sleeves"] = self.factor_backtests(panel, start=dates[start_i])
        self.backtest = res
        return res

    def factor_backtests(self, panel: pd.DataFrame, start=None, h: int = FACTOR_H, top_frac: float = 0.2) -> dict:
        """Classic, published stock-selection rules on the same universe and
        period, for comparison with the ML ranking: 12-1 momentum (Jegadeesh &
        Titman), low volatility (Ang et al.; the Nifty100 Low Volatility 30
        index) and both combined. Each holds the top fifth of the universe for
        a month, equal-weighted, paying the round-trip cost on the names that
        change. No fitting is involved, so there is nothing to overfit; the
        rules are not tuned on this data. The universe is today's index
        members (survivorship bias), which flatters every rule and the
        benchmark alike, momentum the most."""
        need = [f"raw{h}", "mom_12_1", "vol_60"]
        data = panel.dropna(subset=need)
        if start is not None:
            data = data[data.index >= start]
        dates = np.sort(data.index.unique())
        rules = {
            "Momentum 12-1": lambda d: d["mom_12_1"].rank(pct=True),
            "Low volatility": lambda d: (-d["vol_60"]).rank(pct=True),
            "Momentum + low volatility": lambda d: 0.5 * d["mom_12_1"].rank(pct=True) + 0.5 * (-d["vol_60"]).rank(pct=True),
        }
        out, bench, held = {}, [], {k: set() for k in rules}
        series = {k: [] for k in rules}
        turnover = {k: [] for k in rules}
        for i in range(0, len(dates) - 1, h):
            day = data.loc[[dates[i]]].set_index("sym")
            if len(day) < 10:
                continue
            fwd = np.expm1(day[f"raw{h}"])
            bench.append(float(fwd.mean()))
            n = max(3, int(round(top_frac * len(day))))
            for k, score in rules.items():
                top = set(score(day).sort_values(ascending=False).head(n).index)
                changed = 1.0 if not held[k] else len(top - held[k]) / n
                held[k] = top
                turnover[k].append(changed)
                series[k].append(float(fwd[list(top)].mean()) - changed * self.cost)
        if len(bench) < 6:
            return {}
        b = np.array(bench)
        per_year = self.m.days_per_year / h

        def stats(x):
            x = np.asarray(x)
            eq = np.cumprod(1 + x)
            years = len(x) / per_year
            return {"cagr": float(eq[-1] ** (1 / years) - 1), "sharpe": float(x.mean() / x.std() * math.sqrt(per_year)) if x.std() else 0.0,
                    "max_drawdown": float((eq / np.maximum.accumulate(eq) - 1).min())}
        for k in rules:
            out[k] = {**stats(series[k]), "win_rate_vs_benchmark": float((np.array(series[k]) > b).mean()),
                      "turnover": float(np.mean(turnover[k][1:])) if len(turnover[k]) > 1 else 1.0}
        out["Equal-weight universe"] = stats(b)
        return {"holding_days": h, "names": int(max(3, round(top_frac * data.groupby(level=0).size().median()))),
                "periods": len(b), "start": str(pd.Timestamp(dates[0]).date()), "rules": out}


def _records(df: pd.DataFrame) -> list[dict]:
    out = []
    for r in df.to_dict(orient="records"):
        out.append({k: (None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else
                        (round(v, 4) if isinstance(v, float) else v)) for k, v in r.items()})
    return out
