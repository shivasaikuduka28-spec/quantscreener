"""What is "the close" on NSE, and where do expiring Nifty options settle?

The rules changed twice in 2026, by press accounts: until July the official
close was the average price of the last half hour; from 3 August the companies
with derivatives stopped trading at 15:15 and an auction made their close;
since 7 December they trade until 15:30 and the auction follows, while expiring
index options settle on the average of 15:00 to 15:30. Checked here on data:
- the index's official close (NSE's own file) against the last 5-minute bar,
  the average of the last half hour and the level at 15:15;
- how much it moves in each 5-minute slot at the end of the day;
- the level at which NSE settled each weekly expiry, read from its options
  file: in the money, a call's settlement price is that level minus its strike.
"""
import io
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener.data.base import NSE, to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.options.bhavcopy import FIRST_DAY, HEADERS, BhavcopyArchive  # noqa: E402

RULES = (("average of 15:00-15:30 (to July 2026)", date(2026, 8, 2)), ("auction after 15:15 (Aug to 4 Dec)", date(2026, 12, 6)), ("auction after 15:30 (since 7 Dec)", date(2100, 1, 1)))


def rule(d: date) -> str:
    return next(name for name, last in RULES if d <= last)


def official(d: date, http: httpx.Client) -> float | None:
    """The Nifty's closing value in NSE's index file of that day."""
    try:
        r = http.get(f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv")
        t = pd.read_csv(io.BytesIO(r.content))
        t.columns = [c.strip() for c in t.columns]
        return float(t.loc[t["Index Name"].str.strip() == "Nifty 50", "Closing Index Value"].iloc[0])
    except Exception as e:  # noqa: BLE001 - a missing file is reported as a gap
        print(f"{d}: {type(e).__name__}", file=sys.stderr)
        return None


def implied(x: pd.DataFrame, col: str, spot: float) -> tuple[float | None, float, int]:
    """The level the expiring options' prices point to: strike + call - put, at strikes near the money."""
    c, p = (x[(x["type"] == k) & (x["volume"] > 0)].drop_duplicates("strike").set_index("strike")[col] for k in "CP")
    k = c.index.intersection(p.index)
    k = k[np.abs(k / spot - 1) < .02]
    lv = (pd.Series(k, index=k) + c[k] - p[k]).dropna()
    return (float(lv.median()), float((lv.quantile(.75) - lv.quantile(.25)) / 2), len(lv)) if len(lv) else (None, 0.0, 0)


def main():
    t0 = time.time()
    svc = Engine(markets="IN").desks["IN"].index
    bars = to_tz(svc.p.history(svc.m.index_symbol, "5m", "60d"), NSE.tz)
    daily = to_tz(svc.p.history(svc.m.index_symbol, "1d", "3y"), NSE.tz)
    yahoo = {ts.date(): float(c) for ts, c in daily["close"].items()}
    http = httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)

    days = sorted(set(bars.index.date))
    with ThreadPoolExecutor(4) as ex:
        off = dict(zip(days, ex.map(lambda d: official(d, http), days)))
    rows = []
    for d in days:
        b = bars[bars.index.date == d]
        m = b.index.hour * 60 + b.index.minute
        half = b[(m >= 900) & (m < 930)]
        at = lambda minute: float(b["close"][m == minute - 5].iloc[0]) if (m == minute - 5).any() else np.nan
        rows.append({"day": d, "rule": rule(d), "bars": len(b), "last bar": b.index[-1].strftime("%H:%M"), "official": off[d], "yahoo": yahoo.get(d, np.nan),
                     "last": float(b["close"].iloc[-1]), "15:15": at(915), "15:25": at(925), "half": float(((half["high"] + half["low"] + half["close"]) / 3).mean()) if len(half) else np.nan})
    t = pd.DataFrame(rows).set_index("day")
    pct = lambda a, b: 100 * (t[a] / t[b] - 1)
    t["off-last"], t["off-half"], t["off-1515"], t["yahoo-off"] = pct("official", "last"), pct("official", "half"), pct("official", "15:15"), pct("yahoo", "official")
    print("# The Nifty's close\n\n## The official close against the last trades\n\n| Rule | Sessions | Official minus last 5-minute bar: average, typical size, largest | minus the average of the last half hour | minus the 15:15 level | Yahoo's daily close minus the official one, largest |\n|---|---|---|---|---|---|")
    f = lambda x: f"{x.mean():+.3f}%, {np.sqrt((x ** 2).mean()):.3f}%, {x.abs().max():.3f}%"
    for name, g in t.groupby("rule", sort=False):
        print(f"| {name} | {len(g)} | {f(g['off-last'])} | {f(g['off-half'])} | {f(g['off-1515'])} | {g['yahoo-off'].abs().max():.3f}% |")
    print("\n| Day | Bars | Last bar | Official | Last | 15:15 | Half-hour average | Official minus last |\n|---|---|---|---|---|---|---|---|")
    for d, r in t.tail(20).iterrows():
        print(f"| {d:%a %d %b} | {r['bars']} | {r['last bar']} | {r['official']} | {r['last']:.2f} | {r['15:15']:.2f} | {r['half']:.2f} | {r['off-last']:+.3f}% |")

    x = bars.copy()
    x["day"], x["slot"] = x.index.date, x.index.strftime("%H:%M")
    x["r"] = 100 * np.log(x["close"]).groupby(x["day"]).diff()
    x["rule"] = [rule(d) for d in x["day"]]
    x["flat"] = (x["high"] - x["low"]) / x["close"] < 1e-5
    x = x[x["slot"] >= "14:45"]
    print("\n## The last 5-minute bars: typical move, and how often nothing moved at all\n\n| Rule | " + " | ".join(sorted(x["slot"].unique())) + " |\n|---|" + "---|" * x["slot"].nunique())
    for name, g in x.groupby("rule", sort=False):
        s = g.groupby("slot").agg(r=("r", lambda v: np.sqrt((v ** 2).mean())), flat=("flat", "mean"))
        print(f"| {name} | " + " | ".join(f"{a:.3f}% ({100 * b:.0f}% flat)" for a, b in zip(s["r"], s["flat"])) + " |")

    arc = BhavcopyArchive(svc.s.cache_dir)
    seen, out, i = [d for d in sorted(yahoo) if d >= FIRST_DAY], [], 0
    arc.prefetch(seen)
    print(f"files {time.time() - t0:.0f}s", file=sys.stderr, flush=True)
    for d in seen:
        bc = arc.day(d)
        if bc is None:
            continue
        e = bc[bc["expiry"] == d]
        if e.empty:
            continue
        o = off.get(d) or yahoo[d]
        s, ds, n = implied(e, "settle", o)
        z, dz, _ = implied(e, "last", o)
        out.append({"day": d, "rule": rule(d), "official": o, "file": float(e["underlying"].median()), "settle": s, "spread": ds, "n": n, "last trades": z,
                    "half": t["half"].get(d, np.nan), "last": t["last"].get(d, np.nan)})
    e = pd.DataFrame(out).set_index("day")
    print("\n## Where expiring Nifty options settled\n\n| Rule | Expiries | Level in the settlement prices minus the official close: average, largest | The file's index level minus the official close, largest | Level in the last trades minus the official close: average, typical size, largest |\n|---|---|---|---|---|")
    for name, g in e.groupby("rule", sort=False):
        a, b, c = (100 * (g[k] / g["official"] - 1) for k in ("settle", "file", "last trades"))
        print(f"| {name} | {len(g)} | {a.mean():+.3f}%, {a.abs().max():.3f}% | {b.abs().max():.3f}% | {f(c)} |")
    print("\n| Expiry | Official close | Settlement prices point to (spread, strikes) | The file's index level | Last trades point to | Half-hour average | Last bar |\n|---|---|---|---|---|---|---|")
    for d, r in e.tail(24).iterrows():
        print(f"| {d:%d %b %Y} | {r['official']:.2f} | {r['settle'] or float('nan'):.2f} ({r['spread']:.2f}, {r['n']}) | {r['file']:.2f} | {r['last trades'] or float('nan'):.2f} | {r['half']:.2f} | {r['last']:.2f} |")
    d = e.index[-1]
    s = arc.day(d)
    s = s[(s["expiry"] == d) & (np.abs(s["strike"] / e["official"].iloc[-1] - 1) < .008)].sort_values(["type", "strike"])
    print(f"\nThe file's rows near the money on {d}:\n\n```\n{s[['strike', 'type', 'close', 'last', 'settle', 'volume', 'underlying']].to_string(index=False)}\n```\n\nFinished in {time.time() - t0:.0f}s.")


if __name__ == "__main__":
    main()
