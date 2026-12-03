"""Alert rules. Each rule yields (key, kind, title, body, priority, payload);
the key plus a cooldown prevents the same alert from repeating."""
from __future__ import annotations

from datetime import timedelta

from .data.base import now_ist


def _inr(x: float | None) -> str:
    return "n/a" if x is None else f"₹{x:,.0f}" if x >= 100 else f"₹{x:,.2f}"


def stock_alerts(screen: dict, s) -> list[tuple]:
    out = []
    for r in screen.get("rows", []):
        if r.get("score") is None or r["score"] < s.alert_min_buy_score:
            continue
        if r.get("signal") not in ("Strong buy candidate", "Buy candidate"):
            continue
        price, tgt, stop = r["price"], r.get("target_10d"), r.get("stop_loss")
        if not tgt or not stop:
            continue
        gain = 100 * (tgt / price - 1)
        in_zone = r["entry_low"] <= price <= r["entry_high"] * 1.003
        if gain < s.alert_min_upside_pct or not in_zone or (r.get("reward_risk") or 0) < 1.5:
            continue
        up = r.get("upside_pct")
        body = f"{r['symbol']} ({r['sector']}) score {r['score']:.0f}/100 at {_inr(price)}.\n"
        if up is not None:
            body += f"Fair value {_inr(r.get('fair_value'))} ({up:+.1f}% upside). "
        body += (f"Buy zone {_inr(r['entry_low'])}-{_inr(r['entry_high'])}; 10-day target {_inr(tgt)} "
                 f"({gain:+.1f}%), stop {_inr(stop)}, reward/risk {r['reward_risk']:.1f}. "
                 f"Model P(up in 10d) {100 * (r.get('p_up_10d') or 0.5):.0f}%.")
        out.append((f"buy:{r['symbol']}", "stock", f"BUY setup: {r['symbol']} ({r['signal']})", body, "high",
                    {"symbol": r["symbol"]}))
    return out


def nifty_alerts(fc: dict, s) -> list[tuple]:
    out = []
    for row in (fc.get("headline") or {}).get("rows", [])[:2]:
        chg, p = row["median_change_pct"], row["p_up"]
        if abs(chg) >= s.alert_nifty_move_pct and (p >= 0.6 or p <= 0.4):
            d = "UP" if chg > 0 else "DOWN"
            out.append((f"nifty:{row['date']}:{d}", "nifty", f"Nifty {row['name']}: {d} {chg:+.2f}% expected",
                        f"Median {row['median']:,.0f} (50% band {row['low50']:,.0f}-{row['high50']:,.0f}, "
                        f"90% band {row['low90']:,.0f}-{row['high90']:,.0f}). P(up) {100 * p:.0f}%.",
                        "high", {"row": row}))
    return out


def options_alerts(opt: dict | None, s) -> list[tuple]:
    if not opt or not opt.get("strategies"):
        return []
    best = opt["strategies"][0]
    if best["expected_pnl_per_lot"] > 0 and best["prob_profit"] >= 0.6 and (best["ev_to_risk"] or 0) >= 0.1:
        legs = ", ".join(f"{l['side']} {l['strike']:.0f}{l['type']}E @ {l['premium']:.1f}" for l in best["legs"])
        return [(f"opt:{opt['summary'].get('expiry')}:{best['name']}", "options",
                 f"Options idea: {best['name']} ({opt['summary'].get('expiry')})",
                 f"{legs}. Model EV ₹{best['expected_pnl_per_lot']:,.0f}/lot, POP {100 * best['prob_profit']:.0f}%, "
                 f"max loss ₹{abs(best['max_loss_per_lot']):,.0f}/lot. {opt['vol_view']}.", "default", {"strategy": best})]
    return []


def news_alerts(news: dict, s) -> list[tuple]:
    out = []
    cutoff = (now_ist() - timedelta(minutes=45)).isoformat()
    for it in news.get("items", []):
        if it["published"] < cutoff:
            continue
        if it["impact"] >= 0.7 and abs(it["sentiment"]) >= s.alert_news_sentiment:
            tone = "positive" if it["sentiment"] > 0 else "negative"
            syms = ", ".join(it.get("symbols") or []) or "market-wide"
            out.append((f"news:{it['id']}", "news", f"High-impact {tone} news ({syms})",
                        f"{it['title']} [{it['source']}]", "high" if abs(it["sentiment"]) > 0.8 else "default",
                        {"link": it.get("link")}))
    return out
