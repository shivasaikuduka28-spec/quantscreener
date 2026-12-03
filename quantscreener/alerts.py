"""Alert rules, per market. Each rule yields (key, kind, title, body, priority,
payload); the key (prefixed with the market id) plus a cooldown prevents the
same alert from repeating."""
from __future__ import annotations

from datetime import timedelta

from .data.base import now_ist

SHORT = {"IN": "India", "US": "US"}


def _money(x: float | None, cur: str = "₹") -> str:
    if x is None:
        return "n/a"
    sign = "−" if x < 0 else ""
    x = abs(x)
    return f"{sign}{cur}{x:,.0f}" if x >= 1000 else f"{sign}{cur}{x:,.2f}"


def _inr(x: float | None) -> str:  # kept for callers that format rupees
    return _money(x, "₹")


def stock_alerts(screen: dict, s, m=None) -> list[tuple]:
    mid, cur = (m.id, m.currency_symbol) if m is not None else ("IN", "₹")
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
        body = f"{r['symbol']} ({r['sector']}) score {r['score']:.0f}/100 at {_money(price, cur)}.\n"
        if up is not None:
            body += f"Fair value {_money(r.get('fair_value'), cur)} ({up:+.1f}% upside). "
        body += (f"Buy zone {_money(r['entry_low'], cur)}-{_money(r['entry_high'], cur)}; 10-day target "
                 f"{_money(tgt, cur)} ({gain:+.1f}%), stop {_money(stop, cur)}, reward/risk {r['reward_risk']:.1f}. "
                 f"Model P(up in 10d) {100 * (r.get('p_up_10d') or 0.5):.0f}%.")
        n = r.get("earnings_in_sessions")
        if n is not None and n <= 15:
            body += f" Results due in {n} session{'s' if n != 1 else ''} ({r.get('earnings_date')}): expect a gap."
        out.append((f"{mid}:buy:{r['symbol']}", "stock", f"{SHORT.get(mid, mid)} BUY setup: {r['symbol']} ({r['signal']})",
                    body, "high", {"symbol": r["symbol"], "market": mid}))
    return out


def index_alerts(fc: dict, s, m=None) -> list[tuple]:
    mid, name = (m.id, m.index_name) if m is not None else ("IN", "Nifty")
    out = []
    for row in (fc.get("headline") or {}).get("rows", [])[:2]:
        chg, p = row["median_change_pct"], row["p_up"]
        if abs(chg) >= s.alert_index_move_pct and (p >= 0.6 or p <= 0.4):
            d = "UP" if chg > 0 else "DOWN"
            out.append((f"{mid}:index:{row['date']}:{d}", "index", f"{name} {row['name']}: {d} {chg:+.2f}% expected",
                        f"Median {row['median']:,.0f} (50% band {row['low50']:,.0f}-{row['high50']:,.0f}, "
                        f"90% band {row['low90']:,.0f}-{row['high90']:,.0f}). P(up) {100 * p:.0f}%.",
                        "high", {"row": row, "market": mid}))
    return out


nifty_alerts = index_alerts  # backwards-compatible name


def options_alerts(opt: dict | None, s, m=None) -> list[tuple]:
    """Nifty options (India only)."""
    if not opt or not opt.get("strategies"):
        return []
    best = opt["strategies"][0]
    if best["expected_pnl_per_lot"] > 0 and best["prob_profit"] >= 0.6 and (best["ev_to_risk"] or 0) >= 0.1:
        legs = ", ".join(f"{l['side']} {l['strike']:.0f}{l['type']}E @ {l['premium']:.1f}" for l in best["legs"])
        return [(f"IN:opt:{opt['summary'].get('expiry')}:{best['name']}", "options",
                 f"Nifty options idea: {best['name']} ({opt['summary'].get('expiry')})",
                 f"{legs}. Model EV {_money(best['expected_pnl_per_lot'])}/lot, POP {100 * best['prob_profit']:.0f}%, "
                 f"max loss {_money(abs(best['max_loss_per_lot']))}/lot. {opt['vol_view']}.", "default",
                 {"strategy": best, "market": "IN"})]
    return []


def news_alerts(news: dict, s, m=None) -> list[tuple]:
    mid = m.id if m is not None else "IN"
    tz = m.cal.tz if m is not None else None
    out = []
    now = now_ist().astimezone(tz) if tz else now_ist()
    cutoff = (now - timedelta(minutes=45)).isoformat()
    for it in news.get("items", []):
        if it["published"] < cutoff:
            continue
        if it["impact"] >= 0.7 and abs(it["sentiment"]) >= s.alert_news_sentiment:
            tone = "positive" if it["sentiment"] > 0 else "negative"
            syms = ", ".join(it.get("symbols") or []) or "market-wide"
            out.append((f"{mid}:news:{it['id']}", "news", f"{SHORT.get(mid, mid)} high-impact {tone} news ({syms})",
                        f"{it['title']} [{it['source']}]", "high" if abs(it["sentiment"]) > 0.8 else "default",
                        {"link": it.get("link"), "market": mid}))
    return out
