"""Old and new fair values side by side on the live fundamentals, against the Street."""
from __future__ import annotations

import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
pd.set_option("display.width", 260, "display.max_columns", 40, "display.max_rows", 400, "display.max_colwidth", 46)

from quantscreener.config import get_settings  # noqa: E402
from quantscreener.data import get_provider  # noqa: E402
from quantscreener.equity import valuation  # noqa: E402
from quantscreener.markets import get_markets  # noqa: E402

p = get_provider()
print("# Fair value, before and after\n")
for mid, m in get_markets(get_settings()).items():
    f = {s: p.fundamentals(m.ysym(s)) for s in m.universe}
    price = pd.Series({s: float(p.history(m.ysym(s), "1d", "1y")["close"].iloc[-1]) for s in m.universe
                       if len(p.history(m.ysym(s), "1d", "1y"))})
    sector = pd.Series(m.universe).reindex(price.index)
    g = lambda k: pd.Series({s: valuation._f((f.get(s) or {}).get(k)) for s in price.index}, dtype=float)
    d = valuation.fair_values(f, price, sector, m.cost_of_equity)
    pe, eps, feps = g("trailingPE"), g("trailingEps"), g("forwardEps")
    spe = pe.where((pe > 0) & (pe < 150)).groupby(sector).transform("median").fillna(pe[(pe > 0) & (pe < 150)].median())
    gr = g("earningsGrowth").clip(-0.2, 0.4).fillna(0.1)
    old = pd.concat([(feps.where(feps > 0, eps) * spe).where(eps > 0), (eps * (8.5 + 90 * gr.clip(0, .35)).clip(8, 45)).where(eps > 0),
                     *[g("targetMeanPrice").where(g("numberOfAnalystOpinions") >= 3)] * 2], axis=1).median(axis=1)
    t = pd.DataFrame({"kind": d["kind"], "industry": [(f.get(s) or {}).get("industry") for s in price.index], "price": price, "old %": 100 * (old / price - 1),
                      "new %": 100 * (d["fair_value"] / price - 1), "peers %": 100 * (d["fv_peers"] / price - 1), "street target %": 100 * (g("targetMeanPrice") / price - 1),
                      "n": g("numberOfAnalystOpinions"), "conf": d["confidence"], "pb": g("priceToBook"), "roe": g("returnOnEquity"), "pe": d["pe"], "fpe": d["fwd_pe"],
                      "peer pe": d["peer_pe"], "note": d["note"]})
    print(f"## {m.name}\n\n```")
    print("kinds:", d["kind"].value_counts().to_dict(), "| confidence:", d["confidence"].value_counts(dropna=False).to_dict())
    print("industries:", t["industry"].value_counts().head(60).to_dict())
    q = [.05, .25, .5, .75, .95]
    print("upside % quantiles, old:", t["old %"].quantile(q).round(0).to_dict(), "new:", t["new %"].quantile(q).round(0).to_dict(), "street:", t["street target %"].quantile(q).round(0).to_dict())
    x = t.dropna(subset=["old %", "new %", "street target %"])
    print("rank correlation with the Street: old", round(x["old %"].corr(x["street target %"], method="spearman"), 2), "new", round(x["new %"].corr(x["street target %"], method="spearman"), 2))
    print("median upside by kind:\n", t.groupby("kind")[["old %", "new %", "street target %"]].median().round(1).to_string())
    print("\nLenders\n", t[t["kind"].isin(["bank", "lender"])].sort_values("new %", ascending=False).drop(columns=["note", "peer pe"]).to_string(float_format=lambda v: f"{v:,.2f}"))
    print("\nEPS corrected or unreliable\n", t[t["note"].notna()].sort_values("old %", ascending=False).to_string(float_format=lambda v: f"{v:,.1f}"))
    print("\nBiggest changes\n", t.assign(ch=(t["new %"] - t["old %"]).abs()).sort_values("ch", ascending=False).head(45).drop(columns=["ch"]).to_string(float_format=lambda v: f"{v:,.1f}"))
    print("\nHighest new upside\n", t[t["conf"] != "unreliable"].sort_values("new %", ascending=False).head(25).drop(columns=["note"]).to_string(float_format=lambda v: f"{v:,.1f}"))
    print("```\n")
