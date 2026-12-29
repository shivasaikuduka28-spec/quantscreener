"""Alert rules, per market. Each rule yields (key, kind, title, body, priority,
payload); the key (prefixed with the market id) plus a cooldown prevents the
same alert from repeating."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from .data import events
from .data.base import now_ist
from .equity.ranking import shown

SHORT = {"IN": "India", "US": "US"}


def _money(x: float | None, cur: str = "₹") -> str:
    if x is None:
        return "n/a"
    sign = "−" if x < 0 else ""
    x = abs(x)
    return f"{sign}{cur}{x:,.0f}" if x >= 1000 else f"{sign}{cur}{x:,.2f}"


def _inr(x: float | None) -> str:  # kept for callers that format rupees
    return _money(x, "₹")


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


def picks_alerts(rec: dict | None, m) -> list[tuple]:
    """One push when the day's picks are written (before the open)."""
    if not rec or m is None or not rec.get("rated", True):
        return []
    cur, picks = m.currency_symbol, rec.get("picks") or []
    new = [p for p in picks if not p.get("since")]
    seg = {"large": "Large", "mid": "Mid", "small": "Small"}
    lines = []
    for p in new:
        odds = "" if p.get("win_63") is None else f", {p['win_63']:.0f} of 100 like it were up after 3 months"
        lines.append(f"{(seg.get(p.get('segment')) + ' · ') if p.get('segment') else ''}{p['symbol']}: rank {shown(p['score'])}, about {_money(p['price'], cur)}"
                     f"{' (good results)' if p.get('kind') == 'Good results' else ''}{odds}")
    kept = [p["symbol"] for p in picks if p.get("since")]
    if kept:
        lines.append(f"{'Still' if new else 'Nothing new. Still'} on the list: {', '.join(kept)}.")
    if picks:
        body = "\n".join(lines) + "\nBuy at the open or later in the day; sell when a weekly review finds the stock under rank 70. No target and no stop: neither helped in the tests."
    else:
        body = "Nothing on the buy list passes today's checks. Sitting out is a pick too."
    d = date.fromisoformat(rec["date"])
    what = f"{len(new)} new" if new else "nothing new"
    return [(f"{m.id}:picks:{rec['date']}", "picks", f"{SHORT.get(m.id, m.id)} daily picks for {d.day} {d:%b}: {what}", body,
             "default", {"market": m.id, "view": "picks"})]


def portfolio_alerts(orders: dict | None, m, now: datetime | None = None) -> list[tuple]:
    """The model portfolio's trades for the next open, once, as soon as the weekly review is done."""
    if not orders or m is None:
        return []
    d = date.fromisoformat(orders["for"])
    sell, buy = orders["sell"], orders["buy"]
    names = lambda xs: ", ".join(f"{x['symbol']}{'' if x['rank'] is None else ' ' + format(x['rank'], '.0f')}" for x in xs)
    lines = []
    if sell:
        lines.append(f"Sell (no longer in the top 30%): {names(sell)}.")
    if buy:
        lines.append(f"Buy, equal money in each: {names(buy)}.")
    if not lines:
        lines.append("Nothing to change: every holding still ranks in the top 30%.")
    lines.append("The number is the stock's place out of 100. Trades are at the open; the next look is after the week's last close.")
    what = f"{len(sell)} to sell, {len(buy)} to buy" if sell else f"{len(buy)} to buy" if buy else "no changes"
    return [(f"{m.id}:portfolio:{orders['for']}", "portfolio", f"{SHORT.get(m.id, m.id)} model portfolio for {d:%a} {d.day} {d:%b}: {what}",
             "\n".join(lines), "default", {"market": m.id, "view": "portfolio"})]


def _likely_open(fc: dict, day: str) -> str:
    """How much of the next session's move is likely to be in the opening price, and what is left after it."""
    o = fc.get("open")
    if not o or o["date"] != day:
        return ""
    return f" Likely open {o['level']:,.0f} ({_pct(o['gap_pct'], 2)}), so {_pct(o['left_pct'], 2)} of it is left for a trade made at the open."


def index_alerts(fc: dict, s, m=None) -> list[tuple]:
    """A large move expected from the price now. None while the market is shut: what is
    forecast then is nearly all opening gap, which nobody can trade; the morning brief says it."""
    if not fc.get("market_open"):
        return []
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
    trades (1-2 sessions out by default) and only while its backtest shows an
    edge: an idea on the phone reads as advice."""
    if not opt or not opt.get("strategies"):
        return []
    desk = opt.get("desk") or {}
    if not desk.get("active", True) or s.alert_options_min_t > 0 and ((desk.get("backtest") or {}).get("t_stat") or 0) < s.alert_options_min_t:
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
    # before the open part of the move is a gap that will be in the opening price
    since = "" if today and cal.is_open(now) else " from the last close, opening gap included"
    lines = [f"Close: median {r['median']:,.0f} ({_pct(r['median_change_pct'], 2)}), 90% range "
             f"{r['low90']:,.0f}-{r['high90']:,.0f}. P(up) {100 * r['p_up']:.0f}%{since}." + (_likely_open(fc, r["date"]) if since else "")]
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
            worth = f"EV {_whole(b['expected_pnl_per_lot'])}/lot, POP {100 * b['prob_profit']:.0f}%"
            lines.append((f"Options, expiry {exp} ({away}): at the last closing prices {b['name']} comes first ({worth}). "
                          "They open at new prices: the desk decides on those." if desk.get("shut") else
                          f"Options, expiry {exp} ({away}): on paper {b['name']} comes first, {worth}.") + (" " + ctx if ctx else ""))
        else:
            lines.append(f"Options: the desk waits (expiry {exp} is {away}; it trades expiries "
                         f"1-{desk.get('max_sessions')} sessions away).")
    top = [x for x in (screen or {}).get("rows", []) if x.get("signal") == "Buy list"]
    if top:
        lines.append("Top of the ranking: " + ", ".join(f"{x['symbol']} {shown(x['score'])}" for x in top[:4]) + ".")
    sent = (news or {}).get("sentiment") or {}
    if sent.get("n"):
        sc = sent.get("score", 0.0)
        tone = "positive" if sc > 0.1 else "negative" if sc < -0.1 else "neutral"
        lines.append(f"News tone {tone} ({_signed(sc, 2)}, {sent['n']} headlines).")
    title = (f"{m.index_name} {'today' if today else f'on {day:%a %d %b}'}: "
             f"{r['low50']:,.0f}-{r['high50']:,.0f} likely (50% range)")
    return [(f"{m.id}:brief:{now.date().isoformat()}", "brief", title, "\n".join(lines), "default",
             {"market": m.id, "date": now.date().isoformat(), "session": day.isoformat()})]


def news_alerts(news: dict, s, m=None, followed=(), moves: dict[str, float] | None = None, about=None, said=()) -> list[tuple]:
    """Headlines worth interrupting someone for. An AI's reading says which
    matter to the market. The word lists can't: every market-wide alert they
    sent in December was noise ("Toyota car sales fall", "best PSU stocks to
    buy"). Without an AI only plain good or bad news about a stock the app
    follows (its signals, picks and model portfolio) is sent.

    `about(stock, headline)`: whether it is about that company, not its sector.
    `said`: what went out today. A story comes in several versions, so a stock's
    good or bad news is told once a day."""
    from .news.context import news_of_the_day, own_news
    mid = m.id if m is not None else "IN"
    tz = m.cal.tz if m is not None else None
    about = about or (lambda x, it: own_news(it["title"]))
    out, said = [], set(said)

    def new(signs: dict[str, int]) -> list[str]:
        syms = [x for x, sign in signs.items() if sign and f"{x}{sign:+d}" not in said]
        said.update(f"{x}{signs[x]:+d}" for x in syms)
        return syms

    now = now_ist().astimezone(tz) if tz else now_ist()
    cutoff = (now - timedelta(minutes=45)).isoformat()
    for it in news.get("items", []):
        if it["published"] < cutoff:
            continue
        if it.get("scored_by") != "grok":
            signs = {x: news_of_the_day(it, (moves or {}).get(x)) for x in it.get("symbols") or [] if x in followed and about(x, it)}
            syms = new(signs)
            if syms:
                sign = signs[syms[0]]
                out.append((f"{mid}:news:{it['id']}", "news", f"{SHORT.get(mid, mid)}: {'good' if sign > 0 else 'bad'} news for {', '.join(syms)}",
                            f"{it['title']} [{it['source']}]", "default", {"link": it.get("link"), "market": mid, "said": [f"{x}{sign:+d}" for x in syms],
                                                                           **({"symbol": syms[0]} if len(syms) == 1 else {})}))
            continue
        if it["impact"] >= 0.7 and abs(it["sentiment"]) >= s.alert_news_sentiment:
            sign = 1 if it["sentiment"] > 0 else -1
            syms = new(dict.fromkeys(it.get("symbols") or [], sign))
            if it.get("symbols") and not syms:
                continue
            out.append((f"{mid}:news:{it['id']}", "news", f"{SHORT.get(mid, mid)} high-impact {'positive' if sign > 0 else 'negative'} news ({', '.join(syms) or 'market-wide'})",
                        f"{it['title']} [{it['source']}]", "high" if abs(it["sentiment"]) > 0.8 else "default",
                        {"link": it.get("link"), "market": mid, "said": [f"{x}{sign:+d}" for x in syms]}))
    return out
