"""Three questions about the daily index forecast, on ten years of real days.

1. Market shut: is the forecast for 2, 3 or 5 sessions ahead better taken from
   its own model, or is it just the next session's forecast carried on?
2. In the session: the forecast for tomorrow's close used to add (2-day view
   less 1-day view) to today's price. Both views hold the same opening gap,
   damped by different amounts, so the difference may be noise with a lean.
3. After the open: can anything known at the open (the gap, its surprise, the
   overnight moves, the last days, the VIX) tell where the day goes from there?

Every forecast is made by models fitted on earlier sessions only.
"""
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import norm

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
warnings.filterwarnings("ignore", category=RuntimeWarning)
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.features import daily_features  # noqa: E402
from quantscreener.models.backtest import walk_forward  # noqa: E402
from quantscreener.models.forecaster import SHRINK_GRID, _make_models  # noqa: E402
from quantscreener.models.gap import gaps, walk_forward_gap  # noqa: E402

PERIODS = (("all", "1900-01-01", "2100-01-01"), ("to 2022", "1900-01-01", "2022-12-31"), ("2023-26", "2023-01-01", "2100-01-01"))
COST = 0.0004  # both sides


def t_of(x) -> float:
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    return float(x.mean() / x.std(ddof=1) * np.sqrt(len(x))) if len(x) > 5 and x.std() > 0 else float("nan")


def right(a, b) -> float:
    w = (np.sign(a) != 0) & (np.sign(b) != 0)
    return float((np.sign(a) == np.sign(b))[w].mean())


def brier(p, r) -> float:
    return float(1 - ((p - (r > 0)) ** 2).mean() / 0.25)


def after_open(f: pd.DataFrame, o: pd.Series, c: pd.Series, expected: pd.Series, days: int) -> pd.DataFrame:
    """Forecasts of open to close `days` sessions on, made at the open with everything known then."""
    g = gaps(o, c)
    X = f.copy()
    X["gap_now"], X["surprise"] = g, g - expected.reindex(f.index)
    X["dow_next"] = np.r_[X.index.day_of_week[1:], np.nan]
    X = X.iloc[expected.index.size and list(f.index).index(expected.index[0]):]
    sd = np.log(c).diff().ewm(halflife=20, min_periods=20).std().reindex(X.index) * np.sqrt(days)
    y = (np.log(c.shift(-days) / o.shift(-1)).reindex(X.index) / sd)
    n, out, A = len(X), [], X.to_numpy(float)
    yv = y.clip(-5, 5).to_numpy(float)
    for start in range(500, n - days, 63):
        end, tr = min(start + 63, n - days), start - days
        ok = np.isfinite(yv[:tr])
        Xt, yt = A[:tr][ok], yv[:tr][ok]
        nv = len(yt) // 4
        nt = len(yt) - nv - days
        h, r = _make_models(nt)
        h.fit(Xt[:nt], yt[:nt]); r.fit(Xt[:nt], yt[:nt])
        ph, pr, yy = h.predict(Xt[-nv:]), r.predict(Xt[-nv:]), yt[-nv:]
        best = (np.mean(yy ** 2), 0.0, 0.5)
        for w in (0.0, 0.5, 1.0):
            for a in SHRINK_GRID[1:]:
                m = np.mean((yy - a * (w * ph + (1 - w) * pr)) ** 2)
                if m < best[0]:
                    best = (m, a, w)
        _, a, w = best
        h, r = _make_models(len(yt))
        h.fit(Xt, yt); r.fit(Xt, yt)
        raw = w * h.predict(A[start:end]) + (1 - w) * r.predict(A[start:end])
        out.append(pd.DataFrame({"raw": raw, "pred": a * raw, "real": (y * sd).to_numpy()[start:end]}, index=X.index[start:end]))
    return pd.concat(out).dropna()


def main():
    eng = Engine(markets="IN,US")
    for mid in (sys.argv[1:] or ["IN", "US"]):
        d = eng.desks[mid]
        svc = d.index
        idx, vix, cues = svc._daily_inputs()
        idx = svc._complete_daily(idx)
        c, o = idx["close"], idx["open"]
        f = daily_features(idx, vix, cues, svc.cutoffs(idx.index))
        v = svc._align_daily(vix, idx.index)
        t0 = time.time()
        fr = {h: walk_forward(f, c, v, h, svc.daily_bpy, 20, min_train=500, step=63, vol_model=svc.s.daily_vol_model)["_frame"] for h in (1, 2, 3, 5)}
        print(f"{mid} forecasts {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
        one = fr[1]["pred_ret"].rename("one")
        g = gaps(o, c).rename("gap")

        print(f"## {d.m.index_name}\n\n### 1. Market shut: the forecast for later sessions, counted from the last close\n")
        print("| Sessions ahead | Period | n | Error against no view (own model / next session's view carried on) | Right about direction (own / carried) | Skill of P(up) against a coin (own / carried / always the up-rate) |\n|---|---|---|---|---|---|")
        for h in (2, 3, 5):
            x = fr[h].join(one, how="inner")
            sd = (x["hi90"] - x["lo90"]) / (2 * norm.ppf(.95))
            for p, a, b in PERIODS:
                w = x[(x.index >= pd.Timestamp(a, tz=x.index.tz)) & (x.index <= pd.Timestamp(b, tz=x.index.tz))]
                r, s = w["realised"], sd[w.index]
                base = (r ** 2).mean()
                print(f"| {h} | {p} | {len(w)} | {((r - w['pred_ret']) ** 2).mean() / base:.4f} / {((r - w['one']) ** 2).mean() / base:.4f} | {right(w['pred_ret'], r):.3f} / {right(w['one'], r):.3f} | "
                      f"{brier(norm.cdf(w['pred_ret'] / s), r):+.4f} / {brier(norm.cdf(w['one'] / s), r):+.4f} / {brier(np.full(len(r), (r > 0).mean()), r):+.4f} |")

        print("\n### 2. In the session: the step from today's close to a later one\n")
        print("| To | Period | n | Error against no view | Right about direction | Correlation with what happened | Correlation with the opening gap | Following it, a trade before costs | t |\n|---|---|---|---|---|---|---|---|---|")
        for h in (2, 3, 5):
            x = fr[h].join(one, how="inner").join(fr[1]["realised"].rename("r1"), how="inner").join(g)
            step, real = x["pred_ret"] - x["one"], x["realised"] - x["r1"]
            for p, a, b in PERIODS:
                w = (x.index >= pd.Timestamp(a, tz=x.index.tz)) & (x.index <= pd.Timestamp(b, tz=x.index.tz))
                s, r = step[w], real[w]
                gain = (np.sign(s) * r).iloc[::max(1, h - 1)]
                print(f"| {h} | {p} | {int(w.sum())} | {((r - s) ** 2).mean() / (r ** 2).mean():.4f} | {right(s, r):.3f} | {s.corr(r):+.3f} | {s.corr(x['gap'][w]):+.3f} | {100 * gain.mean():+.3f}% | {t_of(gain):+.2f} |")
        big = x["gap"].abs() > 1.0 * np.log(c).diff().rolling(60).std().reindex(x.index)
        s2 = (fr[2]["pred_ret"] - one).reindex(x.index)
        print(f"\nAfter gaps larger than a usual day ({int(big.sum())} of {len(big)} sessions), the step to tomorrow leaned against the gap {100 * float((np.sign(s2[big]) == -np.sign(x['gap'][big])).mean()):.0f}% of the time, "
              f"by {100 * float((-np.sign(x['gap'][big]) * s2[big]).mean()):.3f}% on average; the market then went against the gap {100 * float((np.sign((fr[2]['realised'] - fr[1]['realised']).reindex(x.index)[big]) == -np.sign(x['gap'][big])).mean()):.0f}% of the time.")

        print("\n### 3. After the open, with everything known at the open\n")
        print("| Open to | Period | n | Days with a view | Error against no view | Right about direction | ...the third with the largest view | Following it, a trade after costs | t |\n|---|---|---|---|---|---|---|---|---|")
        exp = walk_forward_gap(f, o, c, min_train=300)["expected"]
        for days in (1, 2):
            z = after_open(f, o, c, exp, days)
            sd = np.log(c).diff().ewm(halflife=20, min_periods=20).std().reindex(z.index) * np.sqrt(days)
            for p, a, b in PERIODS:
                w = z[(z.index >= pd.Timestamp(a, tz=z.index.tz)) & (z.index <= pd.Timestamp(b, tz=z.index.tz))]
                s = sd[w.index]
                has = w["pred"] != 0
                pred, r = w["pred"] * s, w["real"]
                top = (w["raw"].abs() >= w["raw"].abs().quantile(2 / 3))
                gain = (np.sign(w["pred"]) * r - COST)[has].iloc[::days]
                print(f"| {'that close' if days == 1 else 'the next close'} | {p} | {len(w)} | {100 * float(has.mean()):.0f}% | {((r - pred) ** 2).mean() / (r ** 2).mean():.4f} | {right(w['raw'], r):.3f} | {right(w['raw'][top], r[top]):.3f} | "
                      f"{100 * gain.mean() if len(gain) else float('nan'):+.3f}% | {t_of(gain):+.2f} |")
        print(f"{mid} done {time.time() - t0:.0f}s", file=sys.stderr, flush=True)

        print("\n### Where the index earned its return\n\n| Year | Last close to the open | Open to close | Together |\n|---|---|---|---|")
        on, day = np.log(o / c.shift()), np.log(c / o)
        for y, k in on.groupby(on.index.year):
            print(f"| {y} | {100 * k.sum():+.1f}% | {100 * day[k.index].sum():+.1f}% | {100 * (k.sum() + day[k.index].sum()):+.1f}% |")
        print(f"| All | {100 * on.sum():+.1f}% | {100 * day.sum():+.1f}% | {100 * (on.sum() + day[1:].sum()):+.1f}% |\n| A day, t | {100 * on.mean():+.3f}%, {t_of(on):+.1f} | {100 * day.mean():+.3f}%, {t_of(day):+.1f} | |\n")


if __name__ == "__main__":
    main()
