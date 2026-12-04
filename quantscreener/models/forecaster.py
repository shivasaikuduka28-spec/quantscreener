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
            if res.convergence_flag == 0 and 0 < persistence < 0.9999 and np.isfinite(p.to_numpy()).all():
                self.params, self.persistence = p, persistence
            else:
                log.info("GARCH fit rejected (flag %s, persistence %.4f); using EWMA", res.convergence_flag, persistence)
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


VOL_MODELS = {"ewma": EwmaVol, "garch": GarchVol}


@dataclass
class HorizonFit:
    h: int
    alpha: float = 0.0
    resid_q: dict = field(default_factory=dict)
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
                 max_iter: int = 250, vol_model: str = "ewma"):
        self.max_iter = max_iter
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
        self.vol = VOL_MODELS[self.vol_kind](self.bars_per_year, self.vol_halflife, max(self.horizons)).fit(close)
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
            p_val = alpha * (w * ph + (1 - w) * pr)
            resid = yvv - p_val
            fitobj = HorizonFit(h=h, alpha=alpha, w_hgb=w)
            # refit on all rows for recency; calibration keeps validation residuals
            hgb2, ridge2 = _make_models(n, self.max_iter)
            hgb2.fit(X, yv)
            ridge2.fit(X, yv)
            fitobj.hgb, fitobj.ridge = hgb2, ridge2
            fitobj.resid = np.sort(resid)
            fitobj.resid_q = {q: float(np.quantile(resid, q)) for q in QUANTILES}
            raw_p = w * ph + (1 - w) * pr
            hit = np.mean(np.sign(raw_p) == np.sign(yvv)) if alpha > 0 else 0.5
            ic = float(pd.Series(raw_p).corr(pd.Series(yvv), method="spearman")) if np.std(raw_p) > 0 else 0.0
            lo, hi = fitobj.resid_q[0.05], fitobj.resid_q[0.95]
            fitobj.metrics = {
                "val_rows": int(n_val), "train_rows": int(n_tr), "shrink": alpha, "w_hgb": w,
                "val_hit_rate": float(hit), "val_ic": ic,
                "val_mse_vs_zero": float(best[0] / np.mean(yvv ** 2)),
                "band90_width_sigma": float(hi - lo),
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
                "metrics": fit.metrics,
                "vol_model": self.vol_name,
            }
        return out

    def skill_summary(self) -> dict:
        return {h: f.metrics for h, f in self.fits.items()}
