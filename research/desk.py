"""Does the options desk need a view on direction?

Every NSE options file since July 2024. Each day the candidate strategies are
ranked twice at the real closing prices: under the model's forecast as it is,
and under the same range centred on the forward, so that only its width counts.
The top pick is entered at the close after slippage and costs, and settled at
expiry. Decided before the result was seen: if the view adds nothing that can
be told from luck, the desk drops it, because the live desk enters during the
session, when the forecast has no view left.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from quantscreener.engine import Engine  # noqa: E402
from quantscreener.options import backtest as obt  # noqa: E402


def main():
    t0 = time.time()
    svc = Engine(markets="IN").desks["IN"].index
    inputs = svc._daily_inputs()
    log = lambda m: print(f"{time.time() - t0:.0f}s {m}", file=sys.stderr, flush=True)
    res = {name: obt.run(svc, 2000, log_fn=log, inputs=inputs, view=v, keep=0) for name, v in (("with the model's direction", True), ("range only", False))}
    rows = []
    for name, r in res.items():
        print(f"## The desk {name}\n\n```\n{obt.text(r)}\n```\n")
        t = pd.DataFrame(r["trades"])
        t["year"] = t["expiry"].str[:4]
        for label, g in [("all", t), *t.groupby("year"), *((f"{k} session{'s' if k > 1 else ''} before expiry", g) for k, g in t.groupby("sessions")),
                         *((f"options look {k}", g) for k, g in t.groupby(t["vol_view"].str.extract(r"(rich|cheap)")[0].fillna("fair")))]:
            st = obt._stats(g["pnl"].tolist(), g["risk"].tolist(), 365, g["expiry"].tolist())
            rows.append(f"| {name} | {label} | {st['trades']} | {100 * st['win_rate']:.1f}% | {st['total_pnl']:,.0f} | {st['avg_pnl']:,.0f} | {g['expected_pnl'].mean():,.0f} | "
                        f"{100 * st['return_on_risk']:+.1f}% | {'-' if st['t_stat'] is None else format(st['t_stat'], '+.1f')} |")
    print("## Side by side, expiries 1-2 sessions away\n\n| Desk | Trades | n | Won | P&L, ₹ a lot | A trade | Expected | On the money at risk | t |\n|---|---|---|---|---|---|---|---|---|")
    print("\n".join(rows))
    a, b = (pd.DataFrame(r["trades"]).set_index("date") for r in res.values())
    same = a.join(b, how="inner", rsuffix="_b")
    d = (same["pnl"] - same["pnl_b"]).groupby(same["expiry"]).sum()
    print(f"\nDays both traded: {len(same)}, with the same strategy on {100 * float((same['strategy'] == same['strategy_b']).mean()):.0f}% of them. "
          f"The view was worth ₹{(same['pnl'] - same['pnl_b']).mean():,.0f} a trade there (t {d.mean() / d.std() * np.sqrt(len(d)):+.1f}, by expiry).")


if __name__ == "__main__":
    main()
