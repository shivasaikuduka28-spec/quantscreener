"""The equity screener, one per market: every stock's place in the tested
ranking with what stocks in that place went on to do, next to context a buyer
wants to see (fair value, quality, the Street, what the options imply, results
dates, news and exchange warnings).

For India the label comes from ranking.py, whose groups were measured on NSE's
files since 2012, delisted companies included. For the US list no rule passed
the same test, so its stocks are ordered by a plain blend of value, quality and
momentum and are labelled "Not rated".

Value and quality scores and the fair value are shown, but they do not move
the label: past fundamentals as they were known at the time aren't available
for free, so their worth can't be tested here.
"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np
import pandas as pd

from ..data.base import to_tz
from ..features import atr, rsi
from . import ranking as rk
from . import review, valuation

log = logging.getLogger(__name__)

FACTOR_H = 21  # the classic factor portfolios rebalance monthly
COST_ROUND_TRIP = 0.0025  # India default; each market sets its own (Market.cost_round_trip)


def snapshot(df: pd.DataFrame, mkt: pd.Series) -> dict:
    """Where one stock stands on its latest bar (moves as fractions)."""
    x = df.tail(400)
    c = x["close"].astype(float)
    last, lr = float(c.iloc[-1]), np.log(c).diff()
    back = lambda v, n: float(v.iloc[-1] / v.iloc[-1 - n] - 1) if len(v) > n else np.nan
    m = mkt.reindex(x.index).ffill()
    return {"price": last, "atr": float(atr(x).iloc[-1]), "vol": float(lr.tail(60).std()), "vol20": float(lr.tail(20).std()),
            "day_ret": back(c, 1), "ret_5": back(c, 5), "ret_20": back(c, 20), "ret_60": back(c, 60), "ret_120": back(c, 120), "ret_250": back(c, 250),
            "rel_60": back(c, 60) - back(m, 60), "rsi": float(rsi(c).iloc[-1]), "sma200_dist": last / float(c.tail(200).mean()) - 1,
            "hi52_dist": last / float(c.tail(250).max()) - 1}


def with_day(h: pd.DataFrame, d: date, row) -> pd.DataFrame:
    """A price history with one more day from the exchange's file, unless the two don't join up:
    the file has prices as traded, a history is adjusted for splits and dividends since."""
    before = h["close"][h.index.date < d]
    if not len(before) or not row["close"] > 0 or not abs(before.iloc[-1] / row["prev"] - 1) < 0.002:
        return h
    return pd.concat([h, pd.DataFrame({c: [float(row[c])] for c in h.columns}, index=[pd.Timestamp(d, tz=h.index.tz)])]).sort_index()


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
        self.last: dict | None = None
        self.shocks: dict = {}
        # set by the engine
        self.rank_source = None     # callable() -> ranking.Ranker's record (None: this market has no tested ranking)
        self.reviews_source = None  # callable(symbols, now) -> {symbol: review}
        self.implied_source = None  # callable(symbols) -> {symbol: {"iv", "date", "source"}}
        self.events_source = None   # callable() -> {"results": {symbol: date}, "surveillance": {symbol: measure}}
        self.news_source = None     # callable(symbols, sectors) -> {symbol: {"title", "date", ...}}: clearly bad news
        self.day_source = None      # callable(days) -> {day: DataFrame by symbol}: the exchange's own prices
        self._reviews: dict = {}
        self._events: dict = {}
        self._prices: dict = {}
        self._stage = None

    def moves(self, days: int = 5) -> dict[str, float]:
        """The furthest each price went, up or down, from the close before in one of the last sessions."""
        out = {}
        for s, h in self._prices.items():
            x = h[["high", "low", "close"]].tail(days + 1)
            most = x[["high", "low"]].div(x["close"].shift(), axis=0).sub(1).abs().max().max()
            if most == most:
                out[s] = float(most)
        return out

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
        if self.day_source:
            try:
                self._fill(prices, mkt)
            except Exception as e:
                log.warning("days missing from the prices were not filled: %s", e)
        return prices, funds, mkt

    def _fill(self, prices: dict[str, pd.DataFrame], mkt: pd.Series):
        """Add recent sessions a stock's history lacks from the exchange's own file. Yahoo can
        leave one out for a day or longer; the next day's change would then span two sessions,
        and a stop hit on the missing one would go unseen."""
        days = [d for d in mkt.index.date[-11:] if d < self.m.cal.now().date()]
        gaps = {s: [d for d in days if d > h.index[0].date() and d not in have] for s, h in prices.items() for have in [set(h.index.date[-15:])]}
        want = sorted({d for g in gaps.values() for d in g})
        if not want:
            return
        files, n = self.day_source(want), 0
        for s, g in gaps.items():
            for d in g:
                if d in files and s in files[d].index:
                    h = with_day(prices[s], d, files[d].loc[s])
                    n, prices[s] = n + (len(h) > len(prices[s])), h
        log.info("%s: %d stocks lacked a recent session (%s), %d of %d bars filled from the exchange's file", self.m.id, sum(map(bool, gaps.values())),
                 ", ".join(f"{d:%d %b}" for d in want), n, sum(map(len, gaps.values())))

    def run(self, data=None) -> dict:
        prices, funds, mkt = data or self.load()
        if not prices:
            return {"error": "no price data"}
        df = pd.DataFrame.from_dict({s: snapshot(p, mkt) for s, p in prices.items()}, orient="index")
        df["sector"] = [self.universe.get(s, "Other") for s in df.index]
        # India: large / mid / small cap (None elsewhere)
        df["segment"] = [self.m.segments.get(s) for s in df.index] if self.m.segments else None
        self.shocks = review.detect_shocks(prices, mkt)
        self._stage, self._prices = (df, funds), prices
        return self._finish()

    def reapply(self) -> dict | None:
        """Redo the rows with the latest ranking, news reviews and exchange lists
        on the prices already loaded."""
        return self._finish() if self._stage is not None else self.last

    def _finish(self) -> dict:
        df, funds = self._stage
        df = df.copy()
        self._events = (self.events_source() if self.events_source else None) or {}
        self._valuation(df, funds)
        self._earnings(df, funds)
        self._context(df)
        rec = self.rank_source() if self.rank_source else None
        self._rate(df, rec)
        self._cautions(df)
        self._benchmarks(df, funds)
        rows = df.sort_values("score", ascending=False, na_position="last", kind="stable").reset_index(names="symbol")
        out = {
            "generated_at": self.m.cal.now().isoformat(),
            "market": self.m.id, "universe_name": self.m.universe_name, "currency": self.m.currency,
            "cost_round_trip": self.cost,
            "data_source": self.p.name,
            "rated": self.rank_source is not None,
            "ranking": {k: rec.get(k) for k in ("as_of", "made_at", "source", "version", "n")} if rec else None,
            "labels": label_table() if self.rank_source is not None else {},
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
        # peers by type of company, and the Street discounted to today (see valuation.py)
        fv = valuation.fair_values(funds, df["price"], df["sector"], self.m.cost_of_equity)
        df["pe"], df["fwd_pe"], df["sector_pe"] = fv["pe"], fv["fwd_pe"], fv["peer_pe"]
        df["n_analysts"], df["company_kind"] = n_analysts, fv["kind"]
        df["industry"] = [(funds.get(s) or {}).get("industry") for s in df.index]
        for k in ("fv_peers", "fv_street", "peers_basis", "fair_low", "fair_high"):
            df[k] = fv[k]
        df["fv_confidence"], df["fv_note"] = fv["confidence"], fv["note"]
        df["fair_value_base"] = fv["fair_value"]
        ex = fv["fv_peers"]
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
        # a fair value built on inputs that contradict each other is shown with its warning, never counted
        df["upside_pct"] = (100 * (df["fair_value"] / df["price"] - 1)).where(df["fv_confidence"] != "unreliable")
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
        lands on the current or next session): the date the company told the
        exchange where there is one, otherwise Yahoo's estimate."""
        cal = self.m.cal
        today = cal.now().date()
        upcoming = cal.next_trading_days(today, 40, include_start=True)
        official = self._events.get("results") or {}
        dates, sessions, source = [], [], []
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
            source.append("NSE" if official.get(s) else "estimate" if ds else None)
            if official.get(s):
                ds = [date.fromisoformat(official[s])]
            if not ds or min(ds) > upcoming[-1]:
                dates.append(min(ds).isoformat() if ds else None), sessions.append(None)
                continue
            d = min(ds)
            dates.append(d.isoformat()), sessions.append(sum(1 for x in upcoming if x < d))
        df["earnings_date"] = pd.Series(dates, index=df.index, dtype=object)
        df["earnings_in_sessions"] = sessions
        df["earnings_source"] = pd.Series(source, index=df.index, dtype=object)

    def _context(self, df: pd.DataFrame):
        """Value and quality from 0 to 100, for information. Percentiles within
        the stock's segment where there are segments (a small cap is compared
        with small caps, not with Reliance)."""
        seg = df["segment"] if "segment" in df and df["segment"].notna().any() else None

        def _pr(x, higher_better: bool = True):
            if seg is None:
                return _pct_rank(x, higher_better)
            return x.groupby(seg).rank(pct=True, ascending=higher_better).fillna(0.5)
        value = (0.5 * _pr(df["upside_pct"]) + 0.25 * _pr(df["pe"] / df["sector_pe"], False)
                 + 0.25 * _pr(df["pb"], False))
        quality = (0.35 * _pr(df["roe"]) + 0.25 * _pr(df["margin"]) + 0.2 * _pr(df["de"], False)
                   + 0.2 * _pr(df["eps_growth"]))
        df["score_value"], df["score_quality"] = (100 * value).round(1), (100 * quality).round(1)

    def _rate(self, df: pd.DataFrame, rec: dict | None):
        """Place in the ranking, label, what the label was worth, and how far the
        price is likely to move. No target: over 13 years a target and a stop a
        few percent away earned nothing after costs (README)."""
        rows = (rec or {}).get("rows") or {}
        if self.rank_source is None:  # no tested ranking for this market: an order to read the list in, not advice
            mom = 0.5 * _pct_rank(df["ret_250"] - df["ret_20"]) + 0.5 * _pct_rank(df["sma200_dist"])
            df["score_momentum"] = (100 * mom).round(1)
            df["score"] = ((df["score_value"] + df["score_quality"] + df["score_momentum"]) / 3).round(1)
            df["year_pct"], df["from_high_pct"] = 100 * df["ret_250"], 100 * df["hi52_dist"]
        else:
            for col, k in (("score", "rank"), ("score_momentum", "momentum"), ("score_steady", "steady"), ("traded", "traded"), ("rsi2", "rsi2"),
                           ("year_pct", "year_pct"), ("from_high_pct", "from_high_pct")):
                df[col] = pd.Series({s: (rows.get(s) or {}).get(k) for s in df.index}, dtype=float)
            for k in ("fell", "results"):
                df[k] = pd.Series({s: (rows.get(s) or {}).get(k) for s in df.index}, dtype=object)
        out = {}
        for s in df.index:
            r, price = rows.get(s), df.at[s, "price"]
            wait = rk.waiting(r)
            name = rk.label(r["rank"] / 100, bool(wait)) if r else rk.UNRATED
            giant = bool(r and r.get("traded") and r["traded"] <= rk.GIANTS)
            x = {"signal": name, "giant": giant, "gate_note": wait if name == "Wait" else None, "good_results": rk.good_results(r)}
            vol = (r or {}).get("vol") or df.at[s, "vol"]
            for h in (21, 63):
                o, m = rk.odds(name, giant, h) if r else None, rk.moves(name, vol, h)
                x |= {f"win_{h}": o and o["up_pct"], f"avg_{h}": o and o["avg_pct"], f"excess_{h}": o and o["excess_pct"]}
                x |= {f"{k}_{h}": m and price * (1 + m[q] / 100) for k, q in (("low", .10), ("mid", .50), ("high", .90))}
            m = rk.moves(name, vol, 10)
            x |= {"low_10d": m and price * (1 + m[.05] / 100), "high_10d": m and price * (1 + m[.95] / 100)}
            out[s] = x
        for k in next(iter(out.values()), {}):
            text = k in ("signal", "gate_note", "giant", "good_results")
            df[k] = pd.Series({s: v[k] for s, v in out.items()}, dtype=object if text else float)

    def _cautions(self, df: pd.DataFrame):
        """Reasons to look twice that the tests could not cover: exchange
        surveillance, damage found by a news review, an unexplained fall, bad
        news. They don't change the label; the daily picks leave such stocks out."""
        watch = self._events.get("surveillance") or {}
        bad = (self.news_source(list(df.index), dict(df["sector"])) if self.news_source else None) or {}
        out = {}
        for s in df.index:
            c, flag, shock = [], df.at[s, "valuation_flag"], self.shocks.get(s)
            if watch.get(s):
                c.append({"kind": "surveillance", "text": f"On NSE's surveillance list: {watch[s]}"})
            if flag == "structural_hit":
                c.append({"kind": "damage", "text": f"News check found lasting damage. {df.at[s, 'valuation_note'] or ''}".strip()})
            if flag == "unexplained_shock" and shock and shock["kind"] == "drop" and df.at[s, "signal"] != "Wait":
                c.append({"kind": "fall", "text": f"Fell {abs(shock['excess_pct']):.0f}% more than the market explains since {rk._day(shock['date'])}; the cause hasn't been checked"})
            if bad.get(s):
                b = bad[s]
                c.append({"kind": "news", "text": f"{'Bad news for its sector' if b.get('sector') else 'Bad news'} on {rk._day(b['date'])}: {b['title']}", "link": b.get("link")})
            out[s] = c or None
        df["cautions"] = pd.Series(out, dtype=object)

    # -------------------------------------------------------------
    def run_backtest(self, data=None) -> dict:
        """Three published rules on today's list, refreshed daily. The study
        behind the Indian labels is separate (ranking.evidence)."""
        prices, _, mkt = data or self.load()
        frames = []
        for sym, x in prices.items():
            c = x["close"].astype(float)
            c.index = c.index.normalize()
            c = c[~c.index.duplicated(keep="last")]  # a live bar stamped mid-session next to the day's bar
            lr = np.log(c).diff()
            frames.append(pd.DataFrame({"sym": sym, "mom_12_1": np.log(c.shift(20) / c.shift(250)), "vol_60": lr.rolling(60).std(),
                                        f"raw{FACTOR_H}": np.log(c.shift(-FACTOR_H) / c)}))
        if not frames:
            return {"error": "no price data"}
        panel = pd.concat(frames)
        days = np.sort(panel.index.unique())
        res = self.factor_backtests(panel, start=days[int(len(days) * 0.4)])
        if not res:
            return {"error": "not enough history"}
        return {"market": self.m.id, "universe_name": self.m.universe_name, "cost_round_trip": self.cost, "start": res["start"],
                "end": str(pd.Timestamp(days[-1]).date()), "factor_sleeves": res}

    def factor_backtests(self, panel: pd.DataFrame, start=None, h: int = FACTOR_H, top_frac: float = 0.2) -> dict:
        """Classic, published stock-selection rules: 12-1 momentum (Jegadeesh &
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


def label_table() -> dict:
    """What each label went on to do in the tests, for the page's legend."""
    names = (*rk.LABELS, "Good results")
    return {who: {n: {str(h): rk.odds(n, who == "largest", h) for h in (21, 63)} for n in names if rk.odds(n, who == "largest", 21)}
            for who in ("all", "largest")}


def _records(df: pd.DataFrame) -> list[dict]:
    out = []
    for r in df.to_dict(orient="records"):
        out.append({k: (None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else
                        (round(v, 4) if isinstance(v, float) else v)) for k, v in r.items()})
    return out
