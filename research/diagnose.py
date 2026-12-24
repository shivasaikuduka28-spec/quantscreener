"""Post-mortem of everything the hosted app has published, on real prices.

Run by .github/workflows/research.yml with the app's saved database restored.
Prints Markdown: every buy signal and daily pick against the index, its market-cap
segment and its industry; the live ranking skill of each source; the state of
the stock model; and which NSE archive files are reachable for research.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import time
import traceback
from datetime import date

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.basicConfig(level=logging.WARNING)
pd.set_option("display.width", 250, "display.max_columns", 40, "display.max_rows", 400, "display.max_colwidth", 90)

from quantscreener.config import get_settings  # noqa: E402
from quantscreener.data.base import to_tz  # noqa: E402
from quantscreener.engine import Engine  # noqa: E402

BANKS = ["SBIN", "AXISBANK", "ICICIBANK", "HDFCBANK", "KOTAKBANK", "PNB", "BANKBARODA", "CANBK", "UNIONBANK",
         "MAHABANK", "INDIANB", "FEDERALBNK", "IDFCFIRSTB", "INDUSINDBK", "AUBANK", "SHRIRAMFIN", "BAJFINANCE"]


def section(title: str):
    print(f"\n## {title}\n")


def block(x):
    print("```\n" + (x if isinstance(x, str) else x.to_string(index=False, float_format=lambda v: f"{v:,.2f}")) + "\n```")


def guard(fn):
    try:
        fn()
    except Exception:
        print("```\n" + traceback.format_exc()[-3000:] + "\n```")


s = get_settings()
con = sqlite3.connect(s.db_path)
eng = Engine()
closes: dict[tuple, pd.DataFrame] = {}


def hist(mid: str, sym: str) -> pd.DataFrame:
    k = (mid, sym)
    if k not in closes:
        d = eng.desks[mid]
        y = sym if sym.startswith("^") else d.m.ysym(sym)
        h = to_tz(eng.p.history(y, "1d", "1y"), d.cal.tz)
        h = h.copy()
        h.index = [t.date() for t in h.index]
        closes[k] = h[~h.index.duplicated(keep="last")]
    return closes[k]


def panel_close(mid: str) -> pd.DataFrame:
    d = eng.desks[mid]
    return pd.DataFrame({x: hist(mid, x)["close"] for x in d.screener.universe if len(hist(mid, x))}).sort_index()


def signals():
    sig = pd.read_sql("SELECT * FROM signals", con)
    print(f"{len(sig)} signals logged; markets {sig['market'].value_counts().to_dict()}; "
          f"first {sig['opened_at'].min()}, last {sig['opened_at'].max()}")
    out = []
    for mid in sig["market"].unique():
        d = eng.desks[mid]
        px = panel_close(mid)
        idx = hist(mid, d.m.index_symbol)["close"]
        ind = pd.Series(d.screener.universe)
        seg = pd.Series(d.m.segments or {x: "all" for x in ind.index})
        for _, r in sig[sig["market"] == mid].iterrows():
            h = hist(mid, r["symbol"])
            e = date.fromisoformat(r["entry_date"])
            end = date.fromisoformat(r["exit_date"]) if isinstance(r["exit_date"], str) else h.index[-1]
            w = h[(h.index > e) & (h.index <= end)]
            px_end = r["exit"] if pd.notna(r["exit"]) else float(h["close"].iloc[-1])
            base = px[px.index <= e].iloc[-1]
            last = px[px.index <= end].iloc[-1]
            peers = last / base - 1
            same_ind = [x for x in ind.index[ind == ind.get(r["symbol"])] if x in peers.index]
            same_seg = [x for x in seg.index[seg == seg.get(r["symbol"])] if x in peers.index]
            i0, i1 = idx[idx.index <= e].iloc[-1], idx[idx.index <= end].iloc[-1]
            out.append({
                "mkt": mid, "symbol": r["symbol"], "label": r["signal"].replace(" candidate", ""), "score": r["score"],
                "seg": seg.get(r["symbol"]), "industry": str(ind.get(r["symbol"]))[:18], "opened": r["entry_date"][5:],
                "entry": r["entry"], "now/exit": px_end, "outcome": r["outcome"] if isinstance(r["outcome"], str) else "open", "sessions": len(w),
                "ret%": 100 * (px_end / r["entry"] - 1),
                "best%": 100 * (w["high"].max() / r["entry"] - 1) if len(w) else np.nan,
                "worst%": 100 * (w["low"].min() / r["entry"] - 1) if len(w) else np.nan,
                "index%": 100 * (i1 / (r["index_entry"] if pd.notna(r["index_entry"]) else i0) - 1), "segment%": 100 * float(peers[same_seg].mean()),
                "industry%": 100 * float(peers[same_ind].mean()), "n_ind": len(same_ind),
                "target%": 100 * (r["target"] / r["entry"] - 1) if pd.notna(r["target"]) else np.nan,
                "stop%": 100 * (r["stop"] / r["entry"] - 1) if pd.notna(r["stop"]) else np.nan})
    t = pd.DataFrame(out)
    t["vs index"] = t["ret%"] - t["index%"]
    t["vs industry"] = t["ret%"] - t["industry%"]

    def agg(g):
        c = g[g["outcome"] != "open"]
        return pd.Series({"signals": len(g), "closed": len(c), "target": (g["outcome"] == "target").sum(),
                          "stop": (g["outcome"] == "stop").sum(), "time": (g["outcome"] == "time").sum(),
                          "open": (g["outcome"] == "open").sum(), "up now/at exit %": 100 * (g["ret%"] > 0).mean(),
                          "avg ret%": g["ret%"].mean(), "median ret%": g["ret%"].median(), "avg index%": g["index%"].mean(),
                          "avg vs index": g["vs index"].mean(), "beat index %": 100 * (g["vs index"] > 0).mean(),
                          "avg vs segment": (g["ret%"] - g["segment%"]).mean(), "avg vs industry": g["vs industry"].mean()})
    print("\nBy market and label:")
    block(t.groupby(["mkt", "label"]).apply(agg, include_groups=False).reset_index())
    print("\nBy market and segment:")
    block(t.groupby(["mkt", "seg"]).apply(agg, include_groups=False).reset_index())
    print("\nIndia by industry:")
    block(t[t["mkt"] == "IN"].groupby("industry").apply(agg, include_groups=False).reset_index().sort_values("signals", ascending=False).head(20))
    print("\nIndia by opening day:")
    block(t[t["mkt"] == "IN"].groupby("opened").apply(agg, include_groups=False).reset_index())
    cols = ["symbol", "label", "score", "seg", "opened", "entry", "now/exit", "outcome", "sessions", "ret%", "best%", "worst%",
            "index%", "segment%", "industry%", "vs index", "vs industry", "target%", "stop%"]
    print("\nBanks and lenders, every signal:")
    block(t[(t["mkt"] == "IN") & t["symbol"].isin(BANKS)][cols].sort_values(["opened", "symbol"]))
    print("\nAll other India signals:")
    block(t[(t["mkt"] == "IN") & ~t["symbol"].isin(BANKS)][cols].sort_values(["opened", "symbol"]).head(150))
    print("\nUS signals:")
    block(t[t["mkt"] == "US"][cols].sort_values(["opened", "symbol"]).head(80))


def bank_paths():
    px = panel_close("IN")
    d = eng.desks["IN"]
    want = [x for x in BANKS if x in px.columns]
    t = px[want].copy()
    for name, y in (("NIFTY", "^NSEI"), ("BANKNIFTY", "^NSEBANK"), ("PSUBANK", "^CNXPSUBANK"), ("FINNIFTY", "NIFTY_FIN_SERVICE.NS"),
                    ("VIX", "^INDIAVIX"), ("USDINR", "INR=X")):
        try:
            h = to_tz(eng.p.history(y, "1d", "1y"), d.cal.tz)
            h.index = [x.date() for x in h.index]
            t[name] = h["close"][~h.index.duplicated(keep="last")]
        except Exception as e:
            print(name, e)
    t = t[t.index >= date(2026, 11, 20)].ffill()
    base = t[t.index <= date(2026, 12, 8)].iloc[-1]
    rel = (100 * (t / base - 1)).round(1)
    print("Percent change from the 8 December close (columns: names; rows: sessions):")
    block(rel.reset_index(names="date"))
    allr = 100 * (px[px.index <= t.index[-1]].iloc[-1] / px[px.index <= date(2026, 12, 8)].iloc[-1] - 1)
    ind = pd.Series(d.screener.universe).reindex(allr.index)
    g = allr.groupby(ind).agg(["mean", "median", "count"]).sort_values("mean").reset_index()
    print("\nEvery industry since the 8 December close (average of our universe):")
    block(g)
    print(f"\nWhole universe: average {allr.mean():.2f}%, median {allr.median():.2f}%, share up {100 * (allr > 0).mean():.0f}%")


def picks():
    for mid, d in eng.desks.items():
        rep = d.daily_picks()
        print(f"\n**{mid}** summary: {json.dumps(rep.get('stats') or {}, default=str)[:900]}")
        rows = []
        for day in [x for x in [rep.get("latest"), *rep.get("history", [])] if x]:
            for p in day.get("picks", []):
                rows.append({"date": day.get("date"), "made_at": str(day.get("made_at"))[11:16], "before_open": day.get("before_open"),
                             **{k: p.get(k) for k in ("symbol", "segment", "sector", "signal", "score", "price", "target", "stop",
                                                     "status", "return_pct", "excess_pct")}})
        block(pd.DataFrame(rows).head(120) if rows else "no picks")


def live_ic():
    for mid, d in eng.desks.items():
        snaps = eng.store.get(f"eqbench:{mid}") or {}
        px = panel_close(mid)
        rows = []
        for h in (1, 2, 3, 5, 8, 10):
            for src in ("pred_ret_10d", "street_upside_pct", "upside_pct"):
                ics, spread = [], []
                for day, snap in sorted(snaps.items()):
                    after = px[px.index > date.fromisoformat(day)]
                    if len(after) < h:
                        continue
                    f = pd.Series({k: v.get(src) for k, v in snap.items()}, dtype=float)
                    y = after.iloc[h - 1] / pd.Series({k: v.get("price") for k, v in snap.items()}, dtype=float) - 1
                    j = pd.concat([f, y], axis=1).dropna()
                    if len(j) < 20:
                        continue
                    ics.append(j.iloc[:, 0].rank().corr(j.iloc[:, 1].rank()))
                    top = j.nlargest(max(5, len(j) // 5), j.columns[0]).iloc[:, 1].mean()
                    spread.append(100 * (top - j.iloc[:, 1].mean()))
                if ics:
                    rows.append({"horizon": h, "source": src, "days": len(ics), "mean IC": np.mean(ics),
                                 "top fifth minus average %": np.mean(spread)})
        print(f"\n**{mid}**: {len(snaps)} daily snapshots, {min(snaps) if snaps else '-'} to {max(snaps) if snaps else '-'}")
        if rows:
            block(pd.DataFrame(rows))


def model_state():
    for mid, d in eng.desks.items():
        t0 = time.time()
        out = d.screener.run()
        print(f"\n**{mid}** screener run in {time.time() - t0:.0f}s; model: {json.dumps({h: {k: v for k, v in m.items() if k != 'features'} for h, m in out['model'].items()}, default=str)}")
        df = pd.DataFrame(out["rows"])
        print("labels:", df["signal"].value_counts().to_dict(), "| pred_ret_10d > 0 for", f"{100 * (df['pred_ret_10d'] > 0).mean():.0f}%", "of stocks")
        cols = ["symbol", "segment", "sector", "score", "signal", "score_value", "score_quality", "score_momentum", "score_ml",
                "upside_pct", "street_upside_pct", "pred_ret_10d", "p_up_10d", "ret_20", "ret_60", "sma200_dist", "rsi",
                "target_10d", "stop_loss", "reward_risk", "price"]
        df["sector"] = df["sector"].astype(str).str[:16]
        print("top 25:")
        block(df[cols].head(25))
        if mid == "IN":
            print("banks:")
            block(df[df["symbol"].isin(BANKS)][cols])
            top = df[df["signal"].str.contains("uy")]
            print("industries among today's buy labels:", top["sector"].value_counts().to_dict())


def index_forecasts():
    for mid, d in eng.desks.items():
        print(f"\n**{d.m.index_name}** {json.dumps(eng.store.track_record(d.m.index_symbol), default=lambda x: round(x, 3))[:1500]}")
    q = pd.read_sql("SELECT market, outcome, COUNT(*) n, SUM(pnl) pnl, SUM(expected_pnl) expected FROM option_trades GROUP BY 1,2", con)
    block(q)


def news():
    n = pd.read_sql("SELECT published, source, title, sentiment, impact, symbols FROM news WHERE market='IN' AND published>='2026-12-08' "
                    "AND (symbols LIKE '%\"SBIN\"%' OR symbols LIKE '%\"AXISBANK\"%') ORDER BY published", con)
    n["published"] = n["published"].str[5:16]
    print("SBI / Axis headlines:")
    block(n.sort_values("impact", ascending=False).head(45).sort_values("published"))
    m = pd.read_sql("SELECT published, source, title, sentiment, impact FROM news WHERE market='IN' AND published>='2026-12-10' AND "
                    "(title LIKE '%bank%' OR title LIKE '%RBI%' OR title LIKE '%FII%' OR title LIKE '%Nifty%' OR title LIKE '%Sensex%') "
                    "ORDER BY impact DESC LIMIT 60", con)
    m["published"] = m["published"].str[5:16]
    print("\nHighest-impact market and banking headlines:")
    block(m.sort_values("published"))


def reviews():
    ks = [r[0] for r in con.execute("SELECT k FROM kv")]
    pre = pd.Series([k.split(":")[0] for k in ks]).value_counts().to_dict()
    print("stored keys:", pre)
    for k in ks:
        if k.startswith("review") and any(k.endswith(":" + x) for x in ("SBIN", "AXISBANK")):
            print(f"\n{k}:")
            block(json.dumps(eng.store.get(k), indent=1, default=str)[:3500])


def usage():
    u = pd.read_sql("SELECT substr(ts,1,10) day, purpose, model, COUNT(*) calls, SUM(ok) ok, SUM(cost_usd) usd FROM llm_usage GROUP BY 1,2,3 ORDER BY 1", con)
    block(u.tail(60))
    a = pd.read_sql("SELECT market, kind, substr(created,1,10) day, MIN(substr(created,12,5)) first, COUNT(*) n FROM alerts "
                    "WHERE created>='2026-12-11' GROUP BY 1,2,3 ORDER BY 3,1,2", con)
    print("\nAlerts by day:")
    block(a.tail(90))


def archives():
    import httpx
    from quantscreener.data.nse_indices import HEADERS
    c = httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)
    b = "https://nsearchives.nseindia.com/"
    tests = {}
    for d in ("02012017", "02012018", "02012019", "02072019", "01012020", "02012020", "01012021", "03012022", "02012023", "01012024", "23122026"):
        tests[f"full+delivery {d}"] = b + f"products/content/sec_bhavdata_full_{d}.csv"
    for y, m, d in (("2016", "JAN", "04"), ("2018", "JAN", "02"), ("2020", "JAN", "02"), ("2023", "JAN", "02"), ("2024", "JUL", "05")):
        tests[f"old cm {d}{m}{y}"] = b + f"content/historical/EQUITIES/{y}/{m}/cm{d}{m}{y}bhav.csv.zip"
    for d in ("20240708", "20261223"):
        tests[f"udiff cm {d}"] = b + f"content/cm/BhavCopy_NSE_CM_0_0_0_{d}_F_0000.csv.zip"
    for d in ("02012017", "02012020", "23122026"):
        tests[f"index close {d}"] = b + f"content/indices/ind_close_all_{d}.csv"
        tests[f"participant oi {d}"] = b + f"content/nsccl/fao_participant_oi_{d}.csv"
    tests["symbol changes"] = b + "content/equities/symbolchange.csv"
    tests["name changes"] = b + "content/equities/namechange.csv"
    tests["equity list"] = b + "content/equities/EQUITY_L.csv"
    tests["holidays api"] = "https://www.nseindia.com/api/holiday-master?type=trading"
    tests["corporate actions api"] = "https://www.nseindia.com/api/corporates-corporateActions?index=equities"
    rows = []
    for k, u in tests.items():
        t0 = time.time()
        try:
            r = c.get(u)
            head = r.content[:2] == b"PK" and "zip" or r.text[:170].replace("\n", " | ")
            rows.append({"file": k, "status": r.status_code, "KB": len(r.content) / 1024, "sec": time.time() - t0, "head": head})
        except Exception as e:
            rows.append({"file": k, "status": type(e).__name__, "KB": 0, "sec": time.time() - t0, "head": str(e)[:80]})
    block(pd.DataFrame(rows))


print("# Signal post-mortem\n")
print(f"Database {s.db_path}: {os.path.getsize(s.db_path) / 1e6:.1f} MB; universe " + ", ".join(f"{m} {len(d.screener.universe)}" for m, d in eng.desks.items()))
only = set(sys.argv[1:])
for title, fn in (("Every buy signal so far", signals), ("Bank and sector moves", bank_paths), ("Daily picks", picks),
                  ("Live ranking skill", live_ic), ("The stock model now", model_state), ("Index forecasts and options desk", index_forecasts),
                  ("News", news), ("Stored reviews", reviews), ("LLM usage and alerts", usage), ("NSE archive files reachable", archives)):
    if only and fn.__name__ not in only:
        continue
    section(title)
    guard(fn)
    sys.stdout.flush()
