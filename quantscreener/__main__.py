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
    op.add_argument("--days", type=int, default=250, help="trading days to test (archive starts July 2024)")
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
        d.screener.run()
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
            top = (d.screener.last or {}).get("rows", [])[:5]
            if top:
                print(f"Top {d.m.universe_name}: " + ", ".join(f"{r['symbol']} {r['score']:.0f}" for r in top))
            sw = st.get("swing") or {}
            print(f"Swing setups: {len(sw.get('setups', []))} of {sw.get('considered', 0)} strong-signal stocks")
            for x in sw.get("setups", [])[:8]:
                h = x["history"]
                print(f"  {x['symbol']:<12} {x.get('segment') or '':<6} buy {x['buy_at']:>10,.2f} ({x['to_buy_pct']:+.1f}%, "
                      f"{100 * x['p_touch_5d']:.0f}% in 5)  sell {x['sell_at']:>10,.2f} (+{x['swing_pct']:.1f}%)  stop {x['stop']:,.2f}  "
                      f"past year {h['trades']} trades, {100 * h['win_rate']:.0f}% won, avg {h['avg_return_pct']:+.1f}%")
            evs = fc.get("events") or []
            print("Events ahead: " + ("; ".join(f"{e['name']} {e['when']} (moves the {e['session']} close)" for e in evs)
                                      if evs else "none on file in the next 10 sessions"))
            from . import alerts as rules
            b = rules.brief_alerts(st, d.screener.last, d.news.snapshot(), d.s, d.m, d.cal.now(), force=True)
            if b:
                print(f"\nMorning brief as it would read now:\n{b[0][2]}\n{b[0][3]}")
        elif args.cmd == "backtest":
            print(json.dumps({"market": mid, "index": d.index.run_backtests(), "screener": {
                k: v for k, v in d.screener.run_backtest().items() if k != "equity_curve"}}, indent=2, default=str))
        elif args.cmd == "screen":
            res = d.screener.run()
            print(f"\n{d.m.universe_name} ({mid})")
            for r in res["rows"][:15]:
                earn = f"  results in {r['earnings_in_sessions']}s" if r.get("earnings_in_sessions") is not None else ""
                print(f"{r['symbol']:<12} {r['score']:>5.1f}  {r['signal']:<22} price {cur}{r['price']:>9,.2f}  "
                      f"fair {cur}{r['fair_value'] or 0:>9,.2f} ({r['upside_pct'] or 0:+.1f}%)  "
                      f"10d {100 * (r.get('pred_ret_10d') or 0):+.2f}%{earn}")


if __name__ == "__main__":
    main()
