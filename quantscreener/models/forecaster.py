"""Multi-horizon probabilistic forecaster.

For each horizon h the model predicts the h-step log return as a full
distribution (5/25/50/75/95 % quantiles + P(up)). The design choices are
deliberately conservative because markets are close to a random walk:

* Targets are normalised by a volatility estimate (EWMA realised vol blended
  with the market's VIX: India VIX or CBOE VIX), so the learner predicts *risk-adjusted* moves and the bands
  scale automatically with regime.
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
    if vix is not None:
        implied = (vix.reindex(close.index).ffill() / 100) / np.sqrt(bars_per_year)
        both = np.sqrt(0.5 * ewma ** 2 + 0.5 * implied ** 2)
        ewma = both.fillna(ewma)
    floor = ewma.median() * 0.3 if ewma.notna().any() else 1e-4
    return ewma.clip(lower=floor)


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
                 max_iter: int = 250):
        self.max_iter = max_iter
        self.horizons = list(horizons)
        self.bars_per_year = bars_per_year
        self.vol_halflife = vol_halflife
        self.val_frac = val_frac
        self.fits: dict[int, HorizonFit] = {}
        self.feature_names: list[str] = []
        self.trained_rows = 0

    # ------------------------------------------------------------------
    def fit(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None = None) -> "MultiHorizonForecaster":
        sigma = vol_estimate(close, vix, self.bars_per_year, self.vol_halflife)
        feats = feats.loc[close.index]
        self.feature_names = list(feats.columns)
        X_all = feats.to_numpy(dtype=float)
        for h in self.horizons:
            COMPUTE.service()  # let a waiting stock page or refresh run between horizons
            y = np.log(close.shift(-h) / close) / (sigma * np.sqrt(h))
            ok = y.notna().to_numpy() & sigma.notna().to_numpy() & (np.isnan(X_all).mean(axis=1) < 0.3)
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
        self._sigma_last = sigma
        return self

    # ------------------------------------------------------------------
    def predict_last(self, feats: pd.DataFrame, close: pd.Series, vix: pd.Series | None = None,
                     drift_adjust_sigma: float = 0.0) -> dict[int, dict]:
        """Forecast from the most recent row. drift_adjust_sigma shifts the median
        by that many sigmas (used for the news-sentiment overlay)."""
        sigma = vol_estimate(close, vix, self.bars_per_year, self.vol_halflife)
        s_last = float(sigma.iloc[-1])
        x = feats[self.feature_names].iloc[[-1]].to_numpy(dtype=float)
        spot = float(close.iloc[-1])
        out = {}
        for h, fit in self.fits.items():
            sh = s_last * np.sqrt(h)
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
            }
        return out

    def skill_summary(self) -> dict:
        return {h: f.metrics for h, f in self.fits.items()}
