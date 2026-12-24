"""Alert rules, per market. Each rule yields (key, kind, title, body, priority,
payload); the key (prefixed with the market id) plus a cooldown prevents the
same alert from repeating."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .data import events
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
        if r.get("valuation_status") == "reviewed" and r.get("valuation_note"):
            body += f" News check: {r['valuation_note']}"
        n = r.get("earnings_in_sessions")
        if n is not None and n <= 15:
            body += f" Results due in {n} session{'s' if n != 1 else ''} ({r.get('earnings_date')}): expect a gap."
        out.append((f"{mid}:buy:{r['symbol']}", "stock", f"{SHORT.get(mid, mid)} BUY setup: {r['symbol']} ({r['signal']})",
                    body, "high", {"symbol": r["symbol"], "market": mid}))
    return out


def review_alerts(screen: dict, s, m=None, now=None) -> list[tuple]:
    """A news check that moved a stock's fair value: structural damage (or a
    structural boost), or a drop the news doesn't justify. One push per review."""
    mid, cur = (m.id, m.currency_symbol) if m is not None else ("IN", "₹")
    out = []
    for r in (screen or {}).get("rows", []):
        v, flag = r.get("review"), r.get("valuation_flag")
        if not v or r.get("valuation_status") != "reviewed":
            continue
        big_up = v["classification"] == "structural" and v["intrinsic_value_impact_pct"] >= 5
        if flag not in ("structural_hit", "possible_overreaction") and not big_up:
            continue
        if now is not None:
            try:
                from datetime import datetime
                if (now - datetime.fromisoformat(v["generated_at"])).total_seconds() > 86400:
                    continue
            except (KeyError, ValueError, TypeError):
                continue
        sh = r.get("shock")
        what = {"structural_hit": "structural hit", "possible_overreaction": "drop looks overdone"}.get(flag, "structural boost")
        body = ""
        if sh:
            body += f"{sh['kind'].capitalize()} of {sh['move_pct']:+.1f}% since {sh['date']} ({sh['excess_pct']:+.1f}% vs the market). "
        body += (f"{v['classification'].capitalize()}: {v['cause']} Intrinsic value {v['intrinsic_value_impact_pct']:+.0f}% "
                 f"(confidence {100 * v['confidence']:.0f}%). Fair value {_money(r.get('fair_value_base'), cur)} -> "
                 f"{_money(r.get('fair_value'), cur)} vs price {_money(r.get('price'), cur)}.")
        if v.get("watch"):
            body += " Watch: " + "; ".join(v["watch"][:2]) + "."
        out.append((f"{mid}:review:{r['symbol']}:{v['generated_at'][:13]}", "stock",
                    f"{SHORT.get(mid, mid)} {r['symbol']}: {what}", body,
                    "high" if flag == "structural_hit" else "default", {"symbol": r["symbol"], "market": mid}))
    return out


def outage_alerts(outages: list[dict], m, now) -> list[tuple]:
    """An AI provider that refuses our calls (out of credit, a dead key): once a day until it is fixed."""
    where = {"xai": "console.x.ai", "anthropic": "console.anthropic.com"}
    fix = {401: "Create a new key at {w} and update the app's secret.", 402: "Add credit at {w}."}
    out = []
    for o in outages or []:
        w = where.get(o["provider"], "the provider's console")
        body = (f"Since {o['since'][:10]} {o['reason']}. News is scored by simple word rules and fair values are not checked "
                f"against the news until it is back. {fix.get(o.get('status'), 'Check the account at {w}.').format(w=w)}")
        out.append((f"system:llm:{o['provider']}:{now.date().isoformat()}", "system", f"{o['name']} is off: {o['reason']}", body,
                    "default", {"market": m.id if m is not None else None, "view": "costs"}))
    return out


def swing_alerts(sw: dict | None, m, now) -> list[tuple]:
    """A swing setup whose price has come down to its buy level (once a day per stock)."""
    out = []
    if not sw or m is None:
        return out
    cur = m.currency_symbol
    for x in sw.get("setups", []):
        if not x.get("in_zone"):
            continue
        h = x["history"]
        body = (f"Buy near {_money(x['buy_at'], cur)} (now {_money(x['price'], cur)}), sell at {_money(x['sell_at'], cur)} "
                f"(+{x['swing_pct']:.1f}%), stop {_money(x['stop'], cur)}. Over the past year this swing worked "
                f"{100 * h['win_rate']:.0f}% of {h['trades']} times, {h['avg_return_pct']:+.1f}% a trade, ~{h['avg_days']:.0f} sessions.")
        out.append((f"{m.id}:swing:{x['symbol']}:{now.date().isoformat()}", "stock",
                    f"{SHORT.get(m.id, m.id)} {x['symbol']}: at its swing buy level", body, "default",
                    {"symbol": x["symbol"], "market": m.id, "view": "swing"}))
    return out


def picks_alerts(rec: dict | None, m) -> list[tuple]:
    """One push when the day's picks are written (before the open)."""
    if not rec or m is None:
        return []
    cur, picks = m.currency_symbol, rec.get("picks") or []
    if picks:
        seg = {"large": "Large", "mid": "Mid", "small": "Small"}
        lines = [f"{i}. {(seg.get(p.get('segment')) + ' · ') if p.get('segment') else ''}{p['symbol']}: buy {_money(p['entry_low'], cur)}-{_money(p['entry_high'], cur)}, "
                 f"target {_money(p['target'], cur)}, stop {_money(p['stop'], cur)} (R/R {p['reward_risk']:.1f})"
                 for i, p in enumerate(picks, 1)]
        body = "\n".join(lines) + "\nHeld up to 10 sessions; exit at the target or the stop."
    else:
        body = "No stock passes today's bar (a buy signal, reward/risk of 1.2 or more, no results due). Sitting out is a pick too."
    return [(f"{m.id}:picks:{rec['date']}", "picks", f"{SHORT.get(m.id, m.id)} daily picks for {rec['date']}", body,
             "default", {"market": m.id, "view": "picks"})]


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


def _desk_context(desk: dict, cur: str = "₹") -> str:
    """The desk's backtest record and the events before expiry, for alerts."""
    out = []
    bt = desk.get("backtest") or {}
    if bt.get("trades"):
        t = bt.get("t_stat")
        sig = "" if t is None else f", t {_signed(t)}" + (" (below 2: could be luck)" if abs(t) < 2 else "")
        out.append(f"Backtest ({bt['trades']} trades on real NSE prices): made {_whole(bt.get('avg_realised'), cur)} "
                   f"a trade vs {_whole(bt.get('avg_expected'), cur)} expected{sig}.")
    if desk.get("events"):
        out.append("Before expiry: " + "; ".join(f"{e['name']} {e['when']}" for e in desk["events"]) +
                   ". Option prices include these events; the forecast's range does not.")
    return " ".join(out)


def options_alerts(opt: dict | None, s, m=None) -> list[tuple]:
    """Nifty options (India only): the desk's top idea, only for the expiries it
    trades (1-2 sessions out by default)."""
    if not opt or not opt.get("strategies"):
        return []
    desk = opt.get("desk") or {}
    if not desk.get("active", True):
        return []
    best = opt["strategies"][0]
    if best["expected_pnl_per_lot"] > 0 and best["prob_profit"] >= 0.6 and (best["ev_to_risk"] or 0) >= 0.1:
        legs = ", ".join(f"{l['side']} {l['strike']:.0f}{l['type']}E @ {l['premium']:.1f}" for l in best["legs"])
        body = (f"{legs}. Model EV {_money(best['expected_pnl_per_lot'])}/lot, POP {100 * best['prob_profit']:.0f}%, "
                f"max loss {_money(abs(best['max_loss_per_lot']))}/lot. {opt['vol_view']}.")
        ctx = _desk_context(desk)
        return [(f"IN:opt:{opt['summary'].get('expiry')}:{best['name']}", "options",
                 f"Nifty options idea: {best['name']} ({opt['summary'].get('expiry')})",
                 body + (" " + ctx if ctx else ""), "default", {"strategy": best, "market": "IN"})]
    return []


def _signed(x: float, d: int = 1) -> str:
    return f"{'−' if x < 0 else '+'}{abs(x):.{d}f}"


def _pct(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None else f"{_signed(x, d)}%"


def _whole(x: float | None, cur: str = "₹") -> str:
    """Money without paise or cents (option EVs, P&L per lot)."""
    return "n/a" if x is None else f"{'−' if x < 0 else ''}{cur}{abs(x):,.0f}"


def brief_alerts(state: dict, screen: dict | None, news: dict | None, s, m, now, force: bool = False) -> list[tuple]:
    """The morning brief: one push per trading day, from an hour before the
    open until 30 minutes after it, summing up the session ahead. `force`
    builds it at any time (the `once` command prints it); after the close it
    is about the next session."""
    if m is None or not (force or getattr(s, "alert_morning_brief", True)):
        return []
    cal = m.cal
    if not force:
        opens = datetime.combine(now.date(), cal.open, cal.tz)
        if not cal.is_trading_day(now.date()) or not (-timedelta(minutes=30) <= opens - now <= timedelta(hours=1)):
            return []
    fc = state.get("forecast") or {}
    rows = (fc.get("headline") or {}).get("rows") or []
    if not rows:
        return []
    r = rows[0]  # the next close: today's before and during the session
    day = date.fromisoformat(r["date"])
    today = day == now.date()
    lines = [f"Close: median {r['median']:,.0f} ({_pct(r['median_change_pct'], 2)}), 90% range "
             f"{r['low90']:,.0f}-{r['high90']:,.0f}. P(up) {100 * r['p_up']:.0f}%."]
    cues = state.get("cues") or []
    # overseas markets, rates, currencies and commodities: what moved while this market was shut
    overseas = [c for c in cues if c.get("name") in m.global_cues and c.get("change_pct") is not None]
    vix = next((c for c in cues if c.get("name") == m.vix_name and c.get("price")), None)
    parts = []
    if overseas:
        top = sorted(overseas, key=lambda c: -abs(c["change_pct"]))[:4]
        parts.append("Overnight: " + ", ".join(f"{c['name']} {_pct(c['change_pct'])}" for c in top) + ".")
    if vix:
        parts.append(f"{m.vix_name} {vix['price']:.1f}.")
    if parts:
        lines.append(" ".join(parts))
    fl = (state.get("flows") or {}) if m.id == "IN" else {}  # FII/DII flows are an NSE series
    if fl.get("fii_net") is not None:
        def cr(x):
            return f"{_signed(x, 0)[0]}{abs(x):,.0f} cr"
        lines.append(f"FII {cr(fl['fii_net'])}, DII {cr(fl.get('dii_net') or 0.0)} ({fl.get('date')}).")
    # everything since the previous close: what already landed and what is still to come
    evs = events.session_events(cal, day, m.id)
    if evs:
        label = "today's session" if today else f"the {day:%a %d %b} session"
        lines.append(f"Events for {label}: " + "; ".join(
            f"{e.name} {e.when.astimezone(cal.tz):{'%H:%M' if e.when.astimezone(cal.tz).date() == now.date() else '%a %H:%M'}}"
            + (" (already out)" if e.when <= now else "") for e in evs) + ".")
    opt = state.get("options") or {}
    desk = opt.get("desk") or {}
    if opt.get("strategies") and desk:
        exp, n = opt["summary"].get("expiry"), desk.get("sessions_to_expiry")
        away = "today" if n == 0 else f"{n} session{'' if n == 1 else 's'} away"
        if desk.get("active"):
            b = opt["strategies"][0]
            ctx = _desk_context(desk)
            lines.append(f"Options, expiry {exp} ({away}): top pick {b['name']}, "
                         f"EV {_whole(b['expected_pnl_per_lot'])}/lot, POP {100 * b['prob_profit']:.0f}%." +
                         (" " + ctx if ctx else ""))
        else:
            lines.append(f"Options: the desk waits (expiry {exp} is {away}; it trades expiries "
                         f"1-{desk.get('max_sessions')} sessions away).")
    picks = [x for x in (screen or {}).get("rows", []) if x.get("signal") in ("Strong buy candidate", "Buy candidate")]
    if picks:
        lines.append("Screener: " + ", ".join(f"{x['symbol']} {x['score']:.0f}" for x in picks[:4]) + ".")
    sent = (news or {}).get("sentiment") or {}
    if sent.get("n"):
        sc = sent.get("score", 0.0)
        tone = "positive" if sc > 0.1 else "negative" if sc < -0.1 else "neutral"
        lines.append(f"News tone {tone} ({_signed(sc, 2)}, {sent['n']} headlines).")
    title = (f"{m.index_name} {'today' if today else f'on {day:%a %d %b}'}: "
             f"{r['low50']:,.0f}-{r['high50']:,.0f} likely (50% range)")
    return [(f"{m.id}:brief:{now.date().isoformat()}", "brief", title, "\n".join(lines), "default",
             {"market": m.id, "date": now.date().isoformat(), "session": day.isoformat()})]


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
