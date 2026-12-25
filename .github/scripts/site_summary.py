"""What a refresh has just published, in a few lines of the run's log, so that a
look at the run is enough to see whether the site is right.

    python .github/scripts/site_summary.py site
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


def lines(site: Path) -> list[str]:
    def get(name: str) -> dict:
        try:
            got = json.loads((site / "api" / f"{name}.json").read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else {"items": got}
        except (OSError, ValueError):
            return {}
    pct = lambda x: "-" if x is None else f"{x:+.2f}%"
    names = lambda xs: ", ".join(x["symbol"] for x in xs or []) or "none"
    out = []
    for m in [x["id"] for x in get("markets").get("markets", [])]:
        st, fc, opt = get(f"status-{m}"), get(f"forecast-{m}"), get(f"options-{m}")
        sc, pk, pf = get(f"screener-{m}"), get(f"picks-{m}"), get(f"portfolio-{m}")
        head = (fc.get("headline") or {}).get("rows") or [{}]
        out.append(f"{m}: updated {str(st.get('updated_at'))[:16]}, error: {st.get('last_error') or 'none'}; {fc.get('index_name')} {fc.get('spot')} ({'open' if fc.get('market_open') else 'shut'})")
        out.append(f"  {head[0].get('name')} {head[0].get('date')}: median {head[0].get('median', 0):,.0f}, 90% {head[0].get('low90', 0):,.0f}-{head[0].get('high90', 0):,.0f}, P(up) {100 * head[0].get('p_up', 0):.0f}%"
                   + (f"; likely open {fc['open']['level']:,.0f} ({pct(fc['open']['gap_pct'])}), {pct(fc['open']['left_pct'])} left after it" if fc.get("open") else ""))
        rk, rows = st.get("ranking") or {}, sc.get("rows") or []
        labels = ", ".join(f"{k} {v}" for k, v in Counter(r.get("signal") for r in rows).most_common())
        out.append(f"  stocks: {len(rows)}" + (f", ranked on {rk.get('as_of')} ({rk.get('behind')} sessions behind; {(sc.get('ranking') or {}).get('source')}): {labels}" if rk else ""))
        L = pk.get("latest") or {}
        if pk.get("rated") and not L:
            out.append("  picks: no list yet")
        elif L:
            out.append(f"  picks for {L.get('date')} ({L.get('rule')}, written {str(L.get('made_at'))[:16]}): {names(L.get('picks'))}; followed: {len(pk.get('positions') or [])}")
        if pf.get("rated"):
            o = pf.get("orders") or {}
            out.append(f"  portfolio: {len(pf.get('holdings') or [])} held, {pct((pf.get('stats') or {}).get('return_pct'))} since {(pf.get('stats') or {}).get('since')}; orders for {o.get('for')}: sell {names(o.get('sell'))}; buy {names(o.get('buy'))}")
        if opt.get("strategies"):
            bt, top = (opt.get("desk") or {}).get("backtest") or {}, opt["strategies"][0]
            out.append(f"  options {opt['summary'].get('expiry')}: {top['name']} first, EV {top['expected_pnl_per_lot']:,.0f}; {opt.get('vol_view')}; "
                       + (f"backtest {bt['start']} to {bt['end']}: {bt['trades']} trades, t {bt['t_stat']:.1f}" if bt.get("trades") else "no backtest yet"))
        elif opt:
            out.append(f"  options: {opt.get('error')}")
        for t in (get(f"option-trades-{m}").get("closed") or [])[:4]:
            out.append(f"  paper trade {t['entry_date']} to {t['expiry']}, {t['strategy']}: settled at {t['settle']}, {t['pnl']:,.0f}")
        news = get(f"news-{m}")
        out.append(f"  news: {len(news.get('items') or [])} headlines, brief {str((news.get('brief') or {}).get('generated_at') or (news.get('brief') or {}).get('at') or 'none')[:16]}; AI outages: {[o.get('provider') or o for o in (st.get('llm') or {}).get('outages') or []] or 'none'}")
    al = get("alerts").get("items") or []
    out.append(f"alerts: {len(al)}" + "".join(f"\n  {str(a.get('created'))[:16]} {a.get('title')}" for a in al[:6]))
    return out


if __name__ == "__main__":
    print("\n".join(lines(Path(sys.argv[1]))))
