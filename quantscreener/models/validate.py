"""Walk-forward validation on REAL market history that ships with the `arch`
package: daily S&P 500 and NASDAQ Composite prices, 1999-2018 (dot-com bust,
2008, 2011, 2015-16, late 2018). Works offline, so anyone can reproduce the
numbers in the README:

    python -m quantscreener validate

Each prediction comes from a model trained only on earlier data (expanding
window, purged), with the same features and code the live daily model uses.
"""
from __future__ import annotations

import time

import pandas as pd

from ..features import daily_features
from .backtest import walk_forward

KEYS = ("band90_coverage", "band90_width_pct", "interval_score_90_pct", "brier_skill", "direction_hit_rate",
        "n_predictions", "start", "end")


def load(name: str) -> pd.DataFrame:
    from arch.data import nasdaq, sp500
    raw = {"sp500": sp500, "nasdaq": nasdaq}[name].load()
    return raw.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]].astype(float)


def run(datasets=("sp500", "nasdaq"), horizons=(1, 2, 5), vol_models=("ewma", "garch"),
        min_train: int = 1500, step: int = 63, log=print) -> list[dict]:
    rows = []
    for name in datasets:
        df = load(name)
        f = daily_features(df)
        for h in horizons:
            for vm in vol_models:
                t = time.time()
                r = walk_forward(f, df["close"], None, h, 252, 20, min_train=min_train, step=step, vol_model=vm)
                r.pop("_frame", None)
                row = {"data": name, "h": h, "vol_model": vm, **{k: r.get(k) for k in KEYS},
                       "seconds": round(time.time() - t, 1)}
                rows.append(row)
                if log:
                    log(f"{name:<7} h={h} {vm:<6} coverage {row['band90_coverage']:.3f}  width {row['band90_width_pct']:.2f}%"
                        f"  interval score {row['interval_score_90_pct']:.3f}%  Brier skill {row['brier_skill']:+.4f}"
                        f"  ({row['n_predictions']} forecasts, {row['seconds']}s)")
    return rows
