"""The opening gap: where the index is likely to open, given what overseas
markets did since its last close.

A forecast made while a market is shut counts from the last close, and most of
the direction it gets right is this gap. The gap is in the opening price, so
nobody can trade it. Shown on its own, it says how much of a forecast is left
for someone who buys at the open.

A ridge regression of past gaps on the same overnight moves the daily forecast
reads (features.daily_features, `cue_*`): known before the open, nothing else.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

WINDOW = 750     # sessions it learns from: three years, so it follows how the markets hang together now
LEAST = 250
CLIP = 4.0       # standard deviations: one crash must not set the slope
PENALTY = 0.02   # of the number of rows, on standardised moves
WORTH = 0.15     # share of the gaps' variation it must explain to be shown


def gaps(open_: pd.Series, close: pd.Series) -> pd.Series:
    """Each session's following gap: the next open against this close (log)."""
    return np.log(open_.shift(-1) / close)


class GapModel:
    def __init__(self):
        self.beta = None

    def fit(self, feats: pd.DataFrame, gap: pd.Series) -> "GapModel":
        self.cols = [c for c in feats if c.startswith("cue_")]
        X, y = feats[self.cols].tail(WINDOW + 1), gap.tail(WINDOW + 1)
        ok = y.notna() & X.notna().any(axis=1)
        X, y = X[ok].fillna(0.0), y[ok]  # no session overseas since: no move
        if not self.cols or len(y) < LEAST:
            return self
        self.sd = X.std().replace(0.0, 1.0)
        lim = CLIP * float(y.std())
        Z, t = self._z(X), y.clip(-lim, lim).to_numpy(float)
        self.mean = float(t.mean())
        self.beta = np.linalg.solve(Z.T @ Z + PENALTY * len(t) * np.eye(Z.shape[1]), Z.T @ (t - self.mean))
        err = y.to_numpy(float) - self.mean - Z @ self.beta
        self.q = (float(np.quantile(err, .25)), float(np.quantile(err, .75)))
        self.explained = float(1 - (err ** 2).sum() / (y ** 2).sum())
        return self

    def _z(self, X: pd.DataFrame) -> np.ndarray:
        return (X / self.sd).clip(-CLIP, CLIP).to_numpy(float)

    def predict(self, feats: pd.DataFrame) -> np.ndarray | None:
        """The expected gap (log) after each row; None when it could not learn one."""
        if self.beta is None:
            return None
        return self.mean + self._z(feats[self.cols].fillna(0.0)) @ self.beta


def walk_forward_gap(feats: pd.DataFrame, open_: pd.Series, close: pd.Series, min_train: int = 500, step: int = 21) -> pd.DataFrame:
    """The expected and the actual gap of every session, each expected one from
    a model fitted on earlier sessions only."""
    g, out = gaps(open_, close), []
    for start in range(min_train, len(close), step):
        rows = slice(start, start + step)
        p = GapModel().fit(feats.iloc[:start - 1], g.iloc[:start - 1]).predict(feats.iloc[rows])
        if p is not None:
            out.append(pd.DataFrame({"expected": p, "gap": g.iloc[rows]}))
    return pd.concat(out).dropna() if out else pd.DataFrame(columns=["expected", "gap"])


def score(wf: pd.DataFrame) -> dict | None:
    """How well the open was foreseen: right about the side, how much of the gap's variation it explains, and the usual miss."""
    if len(wf) < LEAST:
        return None
    e, g = wf["expected"], wf["gap"]
    big = e.abs() >= e.abs().quantile(2 / 3)
    side = np.sign(e) == np.sign(g)
    return {"n": int(len(wf)), "side_right": float(side.mean()), "side_right_big": float(side[big].mean()), "corr": float(e.corr(g)),
            "explained": float(1 - ((g - e) ** 2).sum() / (g ** 2).sum()), "typical_miss_pct": float(100 * (g - e).abs().median()),
            "typical_gap_pct": float(100 * g.abs().median())}
