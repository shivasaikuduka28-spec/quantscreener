"""Multi-horizon probabilistic forecaster.

For each horizon h the model predicts the h-step log return as a full
distribution (5/25/50/75/95 % quantiles + P(up)). The design choices are
deliberately conservative because markets are close to a random walk:

* Targets are normalised by an h-step volatility forecast, so the learner
  predicts *risk-adjusted* moves and the bands scale with the regime. Two
  volatility models: EWMA of squared returns, or GJR-GARCH(1,1) with Student-t
  errors (the `arch` package), which adds volatility mean reversion and the
  leverage effect. Either is blended with the market's VIX (India VIX or CBOE
  VIX) when it is available. Daily models use GJR-GARCH: in walk-forward tests
  on real S&P 500 and NASDAQ data (1999-2018) it gave narrower bands at the same
  coverage than EWMA. Intraday models keep EWMA, because GARCH on 5-minute bars
  would need the intraday volatility pattern modelled first.
* The point forecast is an ensemble of a shallow, regularised gradient-boosted
  tree model and ridge regression, then *shrunk toward zero* by a factor chosen
  on a purged, chronologically later validation split. If the model has no
  out-of-sample skill the factor goes to 0 and the forecast honestly collapses
  to "no edge" instead of inventing a direction.
* Bands come from split-conformal calibration: empirical quantiles of the
  normalised validation residuals. This captures fat tails and skew and keeps
  the stated coverage close to the realised coverage.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.impute import SimpleImputer

from ..compute import COMPUTE

log = logging.getLogger(__name__)

QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)
SHRINK_GRID = (0.0, 0.25, 0.5, 0.75, 1.0)
MIN_WINDOWS = 60  # non-overlapping validation windows wanted for tail quantiles
SHRINK_PRIOR = 100  # direction calls are trusted in proportion n / (n + this), n = validation windows


def add_returns(a: dict, b: dict) -> dict:
    """Sum of two independent log-return distributions given as quantiles (numbers
    or arrays): the medians add and each side's half-width adds in quadrature."""
    med = a[0.5] + b[0.5]
    return {q: med if q == 0.5 else med + np.copysign(np.hypot(a[q] - a[0.5], b[q] - b[0.5]), q - 0.5) for q in QUANTILES}


def later_days(near: dict, far: dict) -> dict:
    """What the sessions between two horizons add, from both horizons' quantiles
    with no view on direction. Only the next session's view has shown any skill
    (the opening gap), so later sessions carry it on. Forecasts of their own were
    each damped by a different amount, and the difference between two of them
    leaned against the gap for no reason (research/path.py)."""
    med = far[0.5] - near[0.5]
    out = {0.5: med}
    for q in QUANTILES:
        if q != 0.5:
            a, b = near[q] - near[0.5], far[q] - far[0.5]
            out[q] = med + np.copysign(np.sqrt(np.maximum(b * b - a * a, 0.25 * b * b)), q - 0.5)
    return out


def conformal_quantiles(resid: np.ndarray, n_eff: float) -> dict[float, float]:
    """Residual quantiles with split-conformal's finite-sample correction: the
    upper (1-p) quantile is taken at level (1-p)(1 + 1/n), so the band covers
    at least its nominal share of new cases. Overlapping h-step targets carry
    about n/h independent observations, so n is that effective count; with
    few of them the band widens instead of quietly under-covering."""
    n_eff = max(float(n_eff), 1.0)
    out = {}
    for q in QUANTILES:
        if q == 0.5:
            out[q] = float(np.quantile(resid, q))
            continue
        p = min(q, 1 - q)
        p_adj = max(p - (1 - p) / n_eff, 0.0)
        out[q] = float(np.quantile(resid, p_adj if q < 0.5 else 1 - p_adj))
    return out


def vol_estimate(close: pd.Series, vix: pd.Series | None, bars_per_year: float, halflife: int) -> pd.Series:
    """Per-bar volatility: EWMA realised vol, blended 50/50 with VIX when given."""
    lr = np.log(close).diff()
    ewma = np.sqrt((lr ** 2).ewm(halflife=halflife, min_periods=halflife).mean())
    return _blend_floor(ewma ** 2, vix, close.index, bars_per_year, 1)


def _blend_floor(var_h: pd.Series, vix: pd.Series | None, index: pd.Index, bars_per_year: float, h: int) -> pd.Series:
    """sqrt of an h-step variance, blended 50/50 with VIX-implied variance and floored."""
    if vix is not None:
        implied = (vix.reindex(index).ffill() / 100) ** 2 / bars_per_year * h
        var_h = (0.5 * var_h + 0.5 * implied).fillna(var_h)
    s = np.sqrt(var_h)
    floor = s.median() * 0.3 if s.notna().any() else 1e-4
    return s.clip(lower=floor)


class EwmaVol:
    """h-step volatility = per-bar EWMA volatility x sqrt(h)."""
    name = "ewma"

    def __init__(self, bars_per_year: float, halflife: int, max_h: int = 1):
        self.bars_per_year, self.halflife = bars_per_year, halflife

    def fit(self, close: pd.Series) -> "EwmaVol":
        return self

    def sigma(self, close: pd.Series, vix: pd.Series | None, h: int) -> pd.Series:
        return vol_estimate(close, vix, self.bars_per_year, self.halflife) * np.sqrt(h)

    def sigma_at(self, close: pd.Series, vix: pd.Series | None, rows: np.ndarray, steps: np.ndarray) -> np.ndarray:
        """Volatility from bar rows[i] over steps[i] bars ahead."""
        return self.sigma(close, vix, 1).to_numpy()[rows] * np.sqrt(np.asarray(steps, dtype=float))

    def sigma_path(self, close: pd.Series, vix: pd.Series | None, n: int) -> np.ndarray:
        """Volatility from the last bar over 1..n bars ahead."""
        return float(self.sigma(close, vix, 1).iloc[-1]) * np.sqrt(np.arange(1, n + 1))


class GarchVol:
    """GJR-GARCH(1,1) with Student-t errors, estimated once in fit(); sigma()
    then filters any (possibly longer) price series with those fixed parameters,
    so a walk-forward test never uses parameters fitted on its test data. The
    h-step variance is the sum of the 1..h step-ahead variance forecasts made at
    each bar from data up to and including that bar. Falls back to EWMA if the
    `arch` package is missing or the fit fails."""
    name = "gjr-garch"

    def __init__(self, bars_per_year: float, halflife: int, max_h: int = 1):
        self.bars_per_year, self.halflife, self.max_h = bars_per_year, halflife, max(1, max_h)
        self.params = None
        self.persistence = None
        self._fallback = EwmaVol(bars_per_year, halflife)
        self._memo: tuple | None = None

    @staticmethod
    def _model(r: pd.Series):
        from arch import arch_model
        return arch_model(r, mean="Zero", vol="GARCH", p=1, o=1, q=1, dist="t", rescale=False)

    def fit(self, close: pd.Series) -> "GarchVol":
        r = 100 * np.log(close).diff().dropna()
        self.params = None
        if len(r) < 250:
            return self
        try:
            res = self._model(r).fit(disp="off", show_warning=False)
            p = res.params
            persistence = float(p["alpha[1]"] + 0.5 * p["gamma[1]"] + p["beta[1]"])
            # persistence at the stationarity boundary (integrated GARCH, common
            # on samples with a crash in them) still forecasts a few days ahead
            # sensibly: variance then builds up like a sum of flat forecasts
            if res.convergence_flag == 0 and 0 < persistence <= 1.0 + 1e-6 and np.isfinite(p.to_numpy()).all():
                self.params, self.persistence = p, persistence
            else:
                log.debug("GARCH fit rejected (flag %s, persistence %.4f); using EWMA", res.convergence_flag, persistence)
        except Exception as e:  # missing package, singular fit, ...
            log.info("GARCH unavailable (%s); using EWMA", e)
        return self

    @property
    def active(self) -> str:
        return self.name if self.params is not None else self._fallback.name

    def _variance(self, close: pd.Series) -> pd.DataFrame:
        key = (len(close), close.index[-1], float(close.iloc[-1]))
        if self._memo and self._memo[0] == key:
            return self._memo[1]
        r = 100 * np.log(close).diff().dropna()
        fc = self._model(r).fix(self.params).forecast(start=r.index[0], horizon=self.max_h, reindex=False)
        var = fc.variance / 1e4  # back to log-return units, per bar
        self._memo = (key, var)
        return var

    def sigma(self, close: pd.Series, vix: pd.Series | None, h: int) -> pd.Series:
        if self.params is None:
            return self._fallback.sigma(close, vix, h)
        var = self._variance(close)
        k = min(h, self.max_h)
        var_h = var.iloc[:, :k].sum(axis=1) * (h / k)
        return _blend_floor(var_h.reindex(close.index), vix, close.index, self.bars_per_year, h)

    def sigma_at(self, close: pd.Series, vix: pd.Series | None, rows: np.ndarray, steps: np.ndarray) -> np.ndarray:
        return self.sigma(close, vix, 1).to_numpy()[rows] * np.sqrt(np.asarray(steps, dtype=float))

    def sigma_path(self, close: pd.Series, vix: pd.Series | None, n: int) -> np.ndarray:
        return float(self.sigma(close, vix, 1).iloc[-1]) * np.sqrt(np.arange(1, n + 1))


class SessionVol:
    """Intraday volatility that knows the shape of a trading day (5-minute bars).

    A day's close-to-close variance is split into shares w: the overnight gap,
    carried by each session's first bar (its return starts at the previous
    close), and every slot of the session (U-shaped: a busy open and close, a
    quiet midday). The shares are averaged over the training days. The daily
    level is an EWMA run in "variance time", L_t = (1 - a w_k) L_{t-1} + a r_t^2,
    so a day weighs the same whatever the hour and the level reacts to a busy
    open at once. The h-step variance from slot k is L_t times the shares of the
    next h slots: the overnight share only enters a horizon that crosses the
    close, so "to today's close" and "same time tomorrow" get different, honest
    widths. Blended 50/50 with the VIX-implied daily variance, like the others."""
    name = "session"
    LEVEL_HALFLIFE_DAYS = 5.0
    SMOOTH = 3  # slots averaged when smoothing the intraday pattern

    def __init__(self, bars_per_year: float, halflife: int, max_h: int = 1, level_halflife_days: float | None = None):
        self.bars_per_year, self.halflife = bars_per_year, halflife
        self.level_halflife = float(level_halflife_days or self.LEVEL_HALFLIFE_DAYS)
        self.w: np.ndarray | None = None
        self.S = 0
        self.open_minute = 0
        self.bar_minutes = 5
        self._fallback = EwmaVol(bars_per_year, halflife)
        self._memo: tuple | None = None

    @property
    def active(self) -> str:
        return self.name if self.w is not None else self._fallback.name

    @staticmethod
    def _minutes(index: pd.DatetimeIndex) -> np.ndarray:
        return (index.hour * 60 + index.minute).to_numpy()

    def _slots(self, index: pd.DatetimeIndex) -> np.ndarray:
        """Slot of each bar from its clock time (robust to missing bars)."""
        k = (self._minutes(index) - self.open_minute) // self.bar_minutes
        return np.clip(k, 0, self.S - 1).astype(int)

    def fit(self, close: pd.Series) -> "SessionVol":
        self.w, self._memo = None, None
        idx = pd.DatetimeIndex(close.index)
        if len(close) < 500:
            return self
        dates = pd.Series(idx.date)
        mins = pd.Series(self._minutes(idx))
        step = mins.diff()[dates.eq(dates.shift())]
        if step.empty:
            return self
        self.bar_minutes = int(step.mode().iloc[0]) or 5
        self.open_minute = int(mins.groupby(dates).min().mode().iloc[0])
        counts = dates.value_counts()
        self.S = int(counts.mode().iloc[0])
        if self.S < 10:
            return self
        r2 = np.log(close).diff().to_numpy() ** 2
        df = pd.DataFrame({"d": dates, "k": self._slots(idx), "r2": r2})
        full = set(counts[counts == self.S].index) - {dates.iloc[0]}  # first day: no previous close
        df = df[df["d"].isin(full)].dropna()
        piv = df.pivot_table(index="d", columns="k", values="r2", aggfunc="sum")
        piv = piv.reindex(columns=range(self.S)).dropna()
        piv = piv[piv.sum(axis=1) > 0]
        if len(piv) < 10:
            return self
        # Each slot's squared return relative to that day's average intraday
        # slot: removes the day's level without the bias a share-of-the-day
        # ratio has for a big, fat-tailed component like the overnight gap
        x = piv.to_numpy()
        rel = x / x[:, 1:].mean(axis=1, keepdims=True)
        rel = np.minimum(rel, np.quantile(rel, 0.98, axis=0))  # tame one-off news spikes
        w = rel.mean(axis=0)
        inner = pd.Series(w[1:]).rolling(self.SMOOTH, center=True, min_periods=1).mean().to_numpy()
        w = np.r_[w[0], inner]
        if not np.isfinite(w).all() or w.sum() <= 0:
            return self
        self.w = w / w.sum()
        return self

    def _state(self, close: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        """Slots and the daily variance level after each bar."""
        key = (len(close), close.index[-1], float(close.iloc[-1]))
        if self._memo and self._memo[0] == key:
            return self._memo[1]
        idx = pd.DatetimeIndex(close.index)
        slots = self._slots(idx)
        r2 = (np.log(close).diff().to_numpy() ** 2).tolist()
        wk = self.w[slots].tolist()
        a = 1 - 2 ** (-1 / self.level_halflife)
        head = [x for x in r2[1: 1 + 5 * self.S] if x == x]
        cur = float(np.mean(head)) * self.S if head else 1e-4
        level = []
        for x, w in zip(r2, wk):
            if x == x:  # skip NaN
                cur = (1 - a * w) * cur + a * x
            level.append(cur)
        out = (slots, np.asarray(level))
        self._memo = (key, out)
        return out

    def _cum(self, n: int) -> np.ndarray:
        reps = n // self.S + 2
        return np.r_[0.0, np.cumsum(np.tile(self.w, reps))]

    def sigma_at(self, close: pd.Series, vix: pd.Series | None, rows: np.ndarray, steps: np.ndarray,
                 floor: bool = False) -> np.ndarray:
        """Volatility from bar rows[i] over steps[i] bars ahead: the level after
        that bar times the variance shares of the slots those steps cover."""
        rows, steps = np.asarray(rows, dtype=int), np.asarray(steps, dtype=int)
        if self.w is None:
            return self._fallback.sigma_at(close, vix, rows, steps)
        slots, level = self._state(close)
        k = slots[rows]
        cs = self._cum(int(steps.max()) if len(steps) else 1)
        share = cs[k + 1 + steps] - cs[k + 1]
        var = level[rows] * share
        if vix is not None:
            implied = ((vix.reindex(close.index).ffill() / 100) ** 2).to_numpy(dtype=float)[rows]
            implied = implied / (self.bars_per_year / self.S) * share
            var = np.where(np.isfinite(implied), 0.5 * var + 0.5 * implied, var)
        sig = np.sqrt(np.maximum(var, 1e-12))
        if floor and len(sig):
            sig = np.maximum(sig, 0.3 * np.nanmedian(sig))
        return sig

    def sigma(self, close: pd.Series, vix: pd.Series | None, h: int) -> pd.Series:
        if self.w is None:
            return self._fallback.sigma(close, vix, h)
        n = len(close)
        return pd.Series(self.sigma_at(close, vix, np.arange(n), np.full(n, h), floor=True), index=close.index)

    def sigma_path(self, close: pd.Series, vix: pd.Series | None, n: int) -> np.ndarray:
        if self.w is None:
            return self._fallback.sigma_path(close, vix, n)
        return self.sigma_at(close, vix, np.full(n, len(close) - 1), np.arange(1, n + 1))


VOL_MODELS = {"ewma": EwmaVol, "garch": GarchVol, "session": SessionVol}


def make_vol(kind: str, bars_per_year: float, halflife: int, max_h: int):
    """"ewma", "garch", "session", or "session:<level half-life in days>"."""
    name, _, arg = kind.partition(":")
    if name == "session" and arg:
        return SessionVol(bars_per_year, halflife, max_h, level_halflife_days=float(arg))
    return VOL_MODELS[name](bars_per_year, halflife, max_h)


@dataclass
class HorizonFit:
    h: int
    alpha: float = 0.0
    resid_q: dict = field(default_factory=dict)      # band quantiles (finite-sample corrected)
    resid_q_raw: dict = field(default_factory=dict)  # plain empirical quantiles (unbiased, for expected values)
    resid: np.ndarray | None = None
    hgb: object = None
    ridge: object = None
    w_hgb: float = 0.5
    metrics: dict = field(default_factory=dict)

    def raw_predict(self, X: np.ndarray) -> np.ndarray:
        return self.w_hgb * self.hgb.predict(X) + (1 - self.w_hgb) * self.ridge.predict(X)


def _make_models(n: int, max_iter: int = 250):
    hgb = HistGradientBoostingRegressor(
        max_depth=3, learning_rate=0.03 * 250 / max_iter, max_iter=max_iter, min_samples_leaf=max(30, n // 40),
        l2_regularization=1.0, early_stopping=False, random_state=7,
    )
    ridge = make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), Ridge(alpha=50.0))
    return hgb, ridge


class MultiHorizonForecaster:
    def __init__(self, horizons: list[int], bars_per_year: float, vol_halflife: int, val_frac: float = 0.25,
                 max_iter: int = 250, vol_model: str = "ewma", conformal: bool = True):
        self.max_iter = max_iter
        self.conformal = conformal  # False: bands from the plain empirical quantiles
        self.vol_kind = vol_model
        self.horizons = list(horizons)
        self.bars_per_year = bars_per_year
        self.vol_halflife = vol_halflife
        self.val_frac = val_frac
        self.fits: dict[int, HorizonFit] = {}
        self.feature_names: list[str] = []
        self.trained_rows = 0
        self.vol = None

    # ------------------------------------------------------------------
    def fit(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None = None) -> "MultiHorizonForecaster":
        self.vol = make_vol(self.vol_kind, self.bars_per_year, self.vol_halflife, max(self.horizons)).fit(close)
        feats = feats.loc[close.index]
        self.feature_names = list(feats.columns)
        X_all = feats.to_numpy(dtype=float)
        for h in self.horizons:
            COMPUTE.service()  # let a waiting stock page or refresh run between horizons
            sh = self.vol.sigma(close, vix, h)
            y = np.log(close.shift(-h) / close) / sh
            ok = y.notna().to_numpy() & sh.notna().to_numpy() & (np.isnan(X_all).mean(axis=1) < 0.3)
            X, yv = X_all[ok], np.clip(y.to_numpy()[ok], -5, 5)
            n = len(yv)
            if n < 200:
                log.info("horizon %d: only %d rows, skipping", h, n)
                continue
            n_val = int(n * self.val_frac)
            n_tr = n - n_val - h  # purge overlap between train targets and val
            hgb, ridge = _make_models(n_tr, self.max_iter)
            hgb.fit(X[:n_tr], yv[:n_tr])
            ridge.fit(X[:n_tr], yv[:n_tr])
            Xv, yvv = X[n - n_val:], yv[n - n_val:]
            ph, pr = hgb.predict(Xv), ridge.predict(Xv)
            # choose ensemble weight and shrinkage on validation
            best = (np.mean(yvv ** 2), 0.0, 0.5)
            for w in (0.0, 0.5, 1.0):
                p = w * ph + (1 - w) * pr
                for a in SHRINK_GRID[1:]:
                    mse = np.mean((yvv - a * p) ** 2)
                    if mse < best[0]:
                        best = (mse, a, w)
            _, alpha, w = best
            # The shrinkage was picked on n_val / h independent windows; with few
            # of them (long intraday horizons on 60 days of bars) that pick is
            # mostly luck, so direction calls are trusted in proportion
            # n / (n + 100), and so is the validation period's median move.
            windows = n_val / h
            rel = windows / (windows + SHRINK_PRIOR)
            alpha *= rel
            p_val = alpha * (w * ph + (1 - w) * pr)
            resid = yvv - p_val
            n_eff = windows
            if n_eff < MIN_WINDOWS:
                # Too few independent validation windows for tail quantiles (a
                # one-session-ahead target on 60 days of 5-minute bars has ~15):
                # add the training rows' residuals. They are in-sample, but the
                # shrunk point forecast explains a tiny share of the variance.
                p_tr = alpha * (w * hgb.predict(X[:n_tr]) + (1 - w) * ridge.predict(X[:n_tr]))
                resid = np.r_[yv[:n_tr] - p_tr, resid]
                n_eff = len(resid) / h
            resid = resid - (1 - rel) * np.median(resid)  # a trend in a short window is not a forecast
            fitobj = HorizonFit(h=h, alpha=alpha, w_hgb=w)
            # refit on all rows for recency; calibration keeps validation residuals
            hgb2, ridge2 = _make_models(n, self.max_iter)
            hgb2.fit(X, yv)
            ridge2.fit(X, yv)
            fitobj.hgb, fitobj.ridge = hgb2, ridge2
            fitobj.resid = np.sort(resid)
            fitobj.resid_q_raw = {q: float(np.quantile(resid, q)) for q in QUANTILES}
            fitobj.resid_q = conformal_quantiles(resid, n_eff) if self.conformal else dict(fitobj.resid_q_raw)
            raw_p = w * ph + (1 - w) * pr
            hit = np.mean(np.sign(raw_p) == np.sign(yvv)) if alpha > 0 else 0.5
            ic = float(pd.Series(raw_p).corr(pd.Series(yvv), method="spearman")) if np.std(raw_p) > 0 else 0.0
            lo, hi = fitobj.resid_q[0.05], fitobj.resid_q[0.95]
            fitobj.metrics = {
                "val_rows": int(n_val), "train_rows": int(n_tr), "shrink": alpha, "w_hgb": w, "reliability": rel,
                "val_hit_rate": float(hit), "val_ic": ic,
                "val_mse_vs_zero": float(best[0] / np.mean(yvv ** 2)),
                "band90_width_sigma": float(hi - lo), "calib_windows": round(float(n_eff), 1),
                # how much wider the bands are than the plain empirical quantiles
                "band_inflation": float((hi - lo) / max(fitobj.resid_q_raw[0.95] - fitobj.resid_q_raw[0.05], 1e-9)),
            }
            self.fits[h] = fitobj
        self.trained_rows = len(close)
        return self

    def sigma_h(self, close: pd.Series, vix: pd.Series | None, h: int) -> pd.Series:
        """h-step volatility forecast at every bar of `close`, from the fitted vol model."""
        return self.vol.sigma(close, vix, h)

    @property
    def vol_name(self) -> str:
        return getattr(self.vol, "active", getattr(self.vol, "name", "ewma"))

    def flat(self, close: pd.Series, vix: pd.Series | None, h: int) -> dict[float, pd.Series]:
        """Quantiles of the h-step return at every bar with no view on direction."""
        sh = self.sigma_h(close, vix, h)
        return {q: self.fits[h].resid_q[q] * sh for q in QUANTILES}

    # ------------------------------------------------------------------
    def predict_last(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None = None,
                     drift_adjust_sigma: float = 0.0) -> dict[int, dict]:
        """Forecast from the most recent row. drift_adjust_sigma shifts the median
        by that many sigmas (used for the news-sentiment overlay)."""
        x = feats[self.feature_names].iloc[[-1]].to_numpy(dtype=float)
        spot = float(close.iloc[-1])
        out = {}
        for h, fit in self.fits.items():
            sh = float(self.sigma_h(close, vix, h).iloc[-1])
            mu = float(fit.alpha * fit.raw_predict(x)[0]) + drift_adjust_sigma
            qs = {q: mu + fit.resid_q[q] for q in QUANTILES}
            # P(return > 0) = P(resid > -mu) from the empirical residual distribution
            p_up = 1.0 - np.searchsorted(fit.resid, -mu) / len(fit.resid)
            out[h] = {
                "h": h,
                "sigma": sh,
                "mu_sigma": mu,
                "p_up": float(np.clip(p_up, 0.01, 0.99)),
                "q": {q: float(spot * np.exp(v * sh)) for q, v in qs.items()},
                "ret_q": {q: float(v * sh) for q, v in qs.items()},
                "flat_q": {q: float(fit.resid_q[q] * sh) for q in QUANTILES},  # the same with no view on direction
                "metrics": fit.metrics,
                "vol_model": self.vol_name,
            }
        return out

    def _z(self, X: np.ndarray, drift: float = 0.0) -> tuple[np.ndarray, dict[float, np.ndarray]]:
        """Normalised quantiles (median shift + residual quantile) per fitted
        horizon for each row of X: shape (rows, horizons)."""
        hs = np.array(sorted(self.fits))
        mu = np.column_stack([self.fits[h].alpha * self.fits[h].raw_predict(X) for h in hs]) + drift
        return hs, {q: mu + np.array([self.fits[h].resid_q[q] for h in hs]) for q in QUANTILES}

    @staticmethod
    def _interp_rows(hs: np.ndarray, z: np.ndarray, steps: np.ndarray) -> np.ndarray:
        """Row-wise interpolation in sqrt-time (flat beyond the fitted horizons)."""
        x, t = np.sqrt(hs.astype(float)), np.sqrt(np.asarray(steps, dtype=float))
        j = np.clip(np.searchsorted(x, t, side="right") - 1, 0, len(x) - 1)
        j2 = np.minimum(j + 1, len(x) - 1)
        span = np.where(j2 > j, x[j2] - x[j], 1.0)
        f = np.clip((t - x[j]) / span, 0.0, 1.0)
        rows = np.arange(len(z)) if z.ndim == 2 else None
        if rows is None:
            return z[j] * (1 - f) + z[j2] * f
        return z[rows, j] * (1 - f) + z[rows, j2] * f

    def path(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, n: int,
             drift_adjust_sigma: float = 0.0) -> dict[float, np.ndarray]:
        """Quantile log-returns from the last bar to each of the next n bars:
        the normalised forecast interpolated between the fitted horizons, times
        the volatility model's own sigma for that exact horizon (for the
        session model that knows where today's close and the overnight gap fall)."""
        x = feats[self.feature_names].iloc[[-1]].to_numpy(dtype=float)
        hs, z = self._z(x, drift_adjust_sigma)
        steps = np.arange(1, n + 1)
        sig = self.vol.sigma_path(close, vix, n)
        return {q: self._interp_rows(hs, z[q][0], steps) * sig for q in QUANTILES}

    def quantiles_at(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None, rows: np.ndarray,
                     steps: np.ndarray) -> dict[float, np.ndarray]:
        """Quantile log-returns from bar rows[i] over steps[i] bars (walk-forward tests)."""
        X = feats[self.feature_names].iloc[rows].to_numpy(dtype=float)
        hs, z = self._z(X)
        sig = self.vol.sigma_at(close, vix, rows, steps)  # each bar's sigma uses data up to that bar
        return {q: self._interp_rows(hs, z[q], steps) * sig for q in QUANTILES}

    def skill_summary(self) -> dict:
        return {h: f.metrics for h, f in self.fits.items()}
