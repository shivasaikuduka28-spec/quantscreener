"""CLI: python -m quantscreener {serve|once|backtest|screen|report SYMBOL}"""
from __future__ import annotations

import argparse
import json
import logging


def main():
    ap = argparse.ArgumentParser(prog="quantscreener")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run the dashboard + background engine")
    sub.add_parser("once", help="run one refresh cycle and print the Nifty headline forecast")
    sub.add_parser("backtest", help="walk-forward backtests of the Nifty models and the stock screener")
    sub.add_parser("screen", help="print the top of the equity screener")
    rp = sub.add_parser("report", help="analyst report for one stock")
    rp.add_argument("symbol")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from .api import create_app
        from .config import get_settings

        s = get_settings()
        uvicorn.run(create_app(), host=s.host, port=s.port, log_level="info")
        return

    from .engine import Engine

    eng = Engine()
    if args.cmd == "once":
        st = eng.cycle()
        fc = st["forecast"]
        print(f"Nifty spot {fc['spot']:,.1f}  (source: {fc['data_source']}, market open: {fc['market_open']})")
        for r in fc["headline"]["rows"]:
            print(f"  {r['name']:<20} {r['date']}  median {r['median']:>10,.1f} ({r['median_change_pct']:+.2f}%)  "
                  f"50%: {r['low50']:,.0f}-{r['high50']:,.0f}  90%: {r['low90']:,.0f}-{r['high90']:,.0f}  "
                  f"P(up) {100 * r['p_up']:.0f}%")
        if st.get("options"):
            o = st["options"]
            sm = o["summary"]
            print(f"Options {sm['expiry']}: PCR {sm['pcr_oi']:.2f} ({sm['oi_bias']}), max pain {sm['max_pain']:.0f}, "
                  f"implied ±{o['implied_sd_points']:.0f} vs model ±{o['model_sd_points']:.0f} → {o['vol_view']}")
            for x in o["strategies"][:3]:
                print(f"  {x['name']:<26} EV ₹{x['expected_pnl_per_lot']:>8,.0f}/lot  POP {100 * x['prob_profit']:.0f}%")
    elif args.cmd == "backtest":
        print(json.dumps({"nifty": eng.nifty.run_backtests(), "screener": {
            k: v for k, v in eng.screener.run_backtest().items() if k != "equity_curve"}}, indent=2, default=str))
    elif args.cmd == "screen":
        res = eng.screener.run()
        for r in res["rows"][:15]:
            print(f"{r['symbol']:<12} {r['score']:>5.1f}  {r['signal']:<22} price {r['price']:>9.1f}  "
                  f"fair {r['fair_value'] or 0:>9.1f} ({r['upside_pct'] or 0:+.1f}%)  10d {100 * (r.get('pred_ret_10d') or 0):+.2f}%")
    elif args.cmd == "report":
        eng.screener.run()
        print(eng.analyst_report(args.symbol)["text"])


if __name__ == "__main__":
    main()
