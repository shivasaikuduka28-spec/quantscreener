"""CLI: python -m quantscreener {serve|check|once|backtest|options-backtest|screen|report SYMBOL|validate} [--market IN|US]"""
from __future__ import annotations

import argparse
import json
import logging


def main():
    ap = argparse.ArgumentParser(prog="quantscreener")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the dashboard + background engine (all markets in MARKETS)")
    for name, help_ in (("once", "run one refresh cycle and print the index forecast (and Nifty options)"),
                        ("backtest", "walk-forward backtests of the index models and the stock screener"),
                        ("screen", "print the top of the equity screener")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--market", "-m", help="IN or US (default: every enabled market)")
    cp = sub.add_parser("check", help="test every data source and alert channel from this machine")
    cp.add_argument("--market", "-m", help="IN or US (default: every enabled market)")
    cp.add_argument("--stream-seconds", type=float, default=30, help="how long to wait for streamed quotes")
    cp.add_argument("--test-alert", action="store_true", help="also send a test alert to every configured channel")
    cp.add_argument("--json", action="store_true", help="print the results as JSON")
    vp = sub.add_parser("validate", help="walk-forward test of the daily model on real S&P 500 / NASDAQ history "
                                         "(bundled, offline), comparing volatility models")
    vp.add_argument("--quick", action="store_true", help="S&P 500, 1-day horizon only")
    vp.add_argument("--live", action="store_true", help="use each market's own index history from Yahoo instead "
                                                        "(Nifty 50, S&P 500; needs internet), plus the intraday model")
    vp.add_argument("--market", "-m", help="with --live: IN or US (default: every enabled market)")
    op = sub.add_parser("options-backtest", help="the Nifty options desk on real NSE end-of-day option prices "
                                                 "(downloads NSE's F&O bhavcopy archive once, then caches it)")
    op.add_argument("--days", type=int, default=750, help="trading days to test (archive starts July 2024)")
    op.add_argument("--json", action="store_true", help="print the full result as JSON")
    sp = sub.add_parser("snapshot", help="refresh every market once and write the dashboard as a static website "
                                         "(for GitHub Pages; see .github/workflows/deploy.yml)")
    sp.add_argument("out", help="output folder, e.g. site")
    sp.add_argument("--backtests", action="store_true", help="also rerun the daily backtests first")
    rp = sub.add_parser("report", help="analyst report for one stock (market detected from the symbol)")
    rp.add_argument("symbol")
    rp.add_argument("--market", "-m", help="IN or US")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app
        from .config import get_settings

        s = get_settings()
        uvicorn.run(create_app(), host=s.host, port=s.port, log_level="info")
        return

    if args.cmd == "snapshot":  # stock pages queue fits on the compute thread, so not from inside it
        from . import snapshot
        from .engine import Engine
        print(json.dumps(snapshot.build(Engine(), args.out, backtests=args.backtests), indent=2))
        return

    from .compute import COMPUTE

    COMPUTE.run(_command, args)  # every model fit on one thread (see compute.py)


def _command(args):
    if args.cmd == "check":
        from . import doctor
        rows = doctor.run(markets=args.market.upper() if args.market else None,
                          stream_seconds=args.stream_seconds, test_alert=args.test_alert,
                          log=None if args.json else print)
        if args.json:
            print(json.dumps(rows, indent=2))
        return
    if args.cmd == "validate":
        from .models import validate
        if args.live:
            rows = validate.run_live(markets=args.market.upper() if args.market else None,
                                     horizons=(1,) if args.quick else (1, 2, 5))
            if not rows:
                print("No live history could be downloaded (is Yahoo reachable? try: python -m quantscreener check)")
            return
        kw = {"datasets": ("sp500",), "horizons": (1,)} if args.quick else {}
        validate.run(**kw)
        return
    from .engine import Engine

    if args.cmd == "options-backtest":
        from .options import backtest as obt
        eng = Engine(markets="IN")
        d = eng.desks["IN"]
        res = obt.run(d.index, days=args.days, log_fn=print)
        if not res.get("error"):
            eng.store.put("options_backtest:IN", res)
        print(json.dumps(res, indent=2, default=str) if args.json else obt.text(res))
        return
    eng = Engine(markets=args.market.upper() if getattr(args, "market", None) and args.cmd != "report" else None)
    if args.cmd == "report":
        d = eng.desk_for_symbol(args.symbol, args.market)
        d.screen_now()
        print(d.analyst_report(args.symbol)["text"])
        return
    for mid, d in eng.desks.items():
        cur = d.m.currency_symbol
        if args.cmd == "once":
            st = d.cycle()
            fc = st["forecast"]
            print(f"\n{d.m.index_name} {fc['spot']:,.1f}  (source: {fc['data_source']}, market open: {fc['market_open']})")
            for r in fc["headline"]["rows"]:
                print(f"  {r['name']:<20} {r['date']}  median {r['median']:>10,.1f} ({r['median_change_pct']:+.2f}%)  "
                      f"50%: {r['low50']:,.0f}-{r['high50']:,.0f}  90%: {r['low90']:,.0f}-{r['high90']:,.0f}  "
                      f"P(up) {100 * r['p_up']:.0f}%")
            if fc.get("open"):
                o = fc["open"]
                print(f"  Likely open          {o['date']}  {o['level']:>17,.1f} ({o['gap_pct']:+.2f}%)  50%: {o['low50']:,.0f}-{o['high50']:,.0f}  "
                      f"left after the open {o['left_pct']:+.2f}%")
            path = (fc.get("daily") or {}).get("path") or []
            if path:
                base = fc.get("spot") or fc["daily"]["base_close"]
                print("  Next sessions (closing level):")
                for p in path[:5]:
                    print(f"    {p['date']}  median {p['q50']:>10,.1f} ({100 * (p['q50'] / base - 1):+.2f}%)  "
                          f"50%: {p['q25']:,.0f}-{p['q75']:,.0f}  90%: {p['q05']:,.0f}-{p['q95']:,.0f}  P(up) {100 * p['p_up']:.0f}%")
            if st.get("options"):
                o = st["options"]
                sm = o["summary"]
                print(f"Nifty options {sm['expiry']}: PCR {sm['pcr_oi']:.2f} ({sm['oi_bias']}), max pain "
                      f"{sm['max_pain']:.0f}, implied ±{o['implied_sd_points']:.0f} vs model ±{o['model_sd_points']:.0f}"
                      f" → {o['vol_view']}")
                for x in o["strategies"][:3]:
                    print(f"  {x['name']:<26} EV ₹{x['expected_pnl_per_lot']:>8,.0f}/lot  POP {100 * x['prob_profit']:.0f}%")
            print_ranking(d, st)
            evs = fc.get("events") or []
            print("Events ahead: " + ("; ".join(f"{e['name']} {e['when']} (moves the {e['session']} close)" for e in evs)
                                      if evs else "none on file in the next 10 sessions"))
            from . import alerts as rules
            b = rules.brief_alerts(st, d.screener.last, d.news.snapshot(), d.s, d.m, d.cal.now(), force=True)
            if b:
                print(f"\nMorning brief as it would read now:\n{b[0][2]}\n{b[0][3]}")
        elif args.cmd == "backtest":
            print(json.dumps({"market": mid, "index": d.index.run_backtests(), "screener": d.screener.run_backtest()}, indent=2, default=str))
        elif args.cmd == "screen":
            res = d.screen_now()
            rec = res["ranking"]
            print(f"\n{d.m.universe_name} ({mid})" + (f", ranked on the close of {rec['as_of']} from {rec['source']}" if rec else ": not rated, in an untested order"))
            for r in res["rows"][:20]:
                earn = f"  results in {r['earnings_in_sessions']}s" if r.get("earnings_in_sessions") is not None else ""
                odds = "" if r.get("win_63") is None else f"  up after 3 months {r['win_63']:.0f} in 100 ({r['avg_63']:+.1f}% avg)"
                print(f"{r['symbol']:<12} {r['score'] or 0:>5.1f}  {r['signal']:<10} price {cur}{r['price']:>9,.2f}  "
                      f"fair {cur}{r['fair_value'] or 0:>9,.2f} ({r['upside_pct'] or 0:+.1f}%){odds}{earn}")


def print_ranking(d, st: dict):
    """What the stock side of the app says now (the `once` command)."""
    from .equity.ranking import shown
    scr = d.screener.last or {}
    rows, rec = scr.get("rows", []), scr.get("ranking")
    if not rec:
        print(f"{d.m.universe_name}: not rated (no rule passed the tests); first in an untested order: " + ", ".join(r["symbol"] for r in rows[:5]))
        return
    n = {}
    for r in rows:
        n[r["signal"]] = n.get(r["signal"], 0) + 1
    print(f"Ranking on the close of {rec['as_of']} from {rec['source']}: " + ", ".join(f"{k} {v}" for k, v in n.items()))
    print("  Buy list: " + ", ".join(f"{r['symbol']} {shown(r['score'])}" for r in rows if r["signal"] == "Buy list"))
    for r in rows:
        if r["signal"] == "Wait" or r.get("cautions"):
            print(f"  {r['symbol']} {shown(r['score'] or 0)} {r['signal']}: " + "; ".join([r["gate_note"]] * bool(r.get("gate_note")) + [c["text"] for c in r.get("cautions") or []]))
    pf = st.get("portfolio") or {}
    o = pf.get("orders")
    if o:
        what = f"for the open of {o['for']}" if o["pending"] else f"done on {o.get('done')}"
        print(f"Model portfolio, week to {o['week']}, trades {what}: sell " + (", ".join(x["symbol"] for x in o["sell"]) or "nothing") +
              "; buy " + (", ".join(f"{x['symbol']} {shown(x['rank'])} ({x['group']})" for x in o["buy"]) or "nothing"))
        for x in o["passed_over"][:6]:
            print(f"  passed over {x['symbol']} {shown(x['rank'])}: {x['why']}")
    print(f"  {len(pf.get('holdings') or [])} holdings; next review after the close of {pf.get('next_review')}")
    print("  Every stock: " + ", ".join(f"{r['symbol']} {shown(r['score'])}" for r in rows if r["score"] is not None))
    results = [f"{r['symbol']} {r['results']['day']} ({r['results']['move']:+.1f})" for r in rows if r.get("results") and r["results"].get("sessions_ago", 99) <= 5]
    print(f"  Results of the last week and the market's verdict (in usual two-day moves): {', '.join(results) or 'none'}")
    ex, fl = d._exchange or {}, d.context.filings()
    print(f"  From NSE: {len(ex.get('results') or {})} results dates, {len(ex.get('surveillance') or {})} stocks on a surveillance list; "
          f"company filings for {len(fl.get('items') or {})} stocks, last read {fl.get('looked')}")
    for sym, evs in list((d.context.events([r["symbol"] for r in rows], d.screener.universe, n=2) or {}).items())[:12]:
        print(f"    {sym}: " + " | ".join(f"{e['when'][:16]} [{e['source']}] {e['title'][:110]}" for e in evs))
    dips = st.get("swing") or {}
    print(f"Dips in strong stocks: {len(dips.get('setups', []))} of {dips.get('considered', 0)}: " +
          ", ".join(f"{x['symbol']} (rank {shown(x['score'])}, RSI2 {x['rsi2']:.0f})" for x in dips.get("setups", [])[:10]))


if __name__ == "__main__":
    main()
