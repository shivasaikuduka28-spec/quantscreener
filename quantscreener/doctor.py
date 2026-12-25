"""`python -m quantscreener check`: tests every data source and alert channel
from the machine the app runs on, so you know what works there before you
rely on it. Run it after installing and whenever data looks wrong.

The answer depends on where it runs: a home connection reaches NSE's website,
most cloud servers don't, and Yahoo throttles some servers. Every probe
downloads fresh data (the disk cache is bypassed) and none of them costs
money: LLM keys are checked by listing models, not by generating text.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import httpx

MARK = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL", "off": "off "}

HINTS = {
    "yahoo": "Yahoo Finance did not answer from this network, so prices fall back to the last cached data. "
             "If it persists, Yahoo is throttling this IP address: run the app from a home connection, "
             "or wait an hour and run the check again.",
    "nse": "NSE's website refuses this network (normal for cloud servers and data centres). "
           "Set UPSTOX_ANALYTICS_TOKEN in .env for the Nifty option chain (free; see the README).",
    "upstox": "The Upstox token was refused or Upstox did not answer. Tokens last a year and a new one "
              "revokes the old one: generate a fresh Analytics Token and update .env.",
    "archive": "NSE's file archive refuses this network too, so backtesting the options desk on real end-of-day "
               "option prices needs a connection NSE allows (a home connection usually is).",
    "stream": "Streaming quotes are unavailable, so quotes are polled at every refresh instead "
              "(a minute or so behind).",
    "news": "No news feed answered from this network, so headlines, news sentiment and news alerts are off.",
    "llm": "An LLM key did not work. The app runs without it (no AI notes); fix the key in .env.",
    "alerts": "A notification channel failed; check its settings in .env.",
    "benchmarks": "A comparison source did not answer, so its column stays empty on the dashboard; "
                  "every other source and our own forecasts carry on.",
    "calendar": "A hand-kept calendar is running out; the detail line says which file to update and where "
                "the official dates come from.",
    "security": "APP_PASSWORD is empty, so anyone who can reach this server can open the dashboard. "
                "Set it in .env before exposing the app to the internet.",
}


class Check:
    def __init__(self, log=print):
        self.rows: list[dict] = []
        self.log = log

    def probe(self, group: str, name: str, fn) -> dict:
        t = time.time()
        try:
            status, detail = fn()
        except Exception as e:  # one broken probe must not stop the report
            status, detail = "fail", f"{type(e).__name__}: {e}"[:240]
        row = {"group": group, "check": name, "status": status, "detail": detail,
               "seconds": round(time.time() - t, 1)}
        self.rows.append(row)
        if self.log:
            self.log(f"{MARK[status]} {name:<36} {detail}  ({row['seconds']}s)")
        return row


# ---------------------------------------------------------------- Yahoo ----
def _history(p, sym: str, interval: str, period: str, min_rows: int, cal=None):
    def fn():
        df = p.history(sym, interval, period)
        if df is None or df.empty:
            why = (getattr(p, "last_error", None) or "no data").split(". See https://curl.se")[0]
            paused = p.status()["yahoo"]["paused_seconds"] if hasattr(p, "status") else 0
            return "fail", why + (f" (requests paused {paused}s after rate limiting)" if paused else "")
        first, last = df.index[0], df.index[-1]
        intraday = interval.endswith("m")
        detail = (f"{len(df)} bars, {first:%Y-%m-%d} to {last:%Y-%m-%d %H:%M}" if intraday
                  else f"{len(df)} bars, {first:%Y-%m-%d} to {last:%Y-%m-%d}, last close {df['close'].iloc[-1]:,.2f}")
        if len(df) < min_rows:
            return "warn", detail + f" (expected at least {min_rows})"
        if intraday and cal is not None and cal.is_open():
            age = (cal.now() - last).total_seconds() / 60
            if age > 30:
                return "warn", detail + f"; newest bar is {age:.0f} min old while the market is open"
            detail += f"; {age:.0f} min behind"
        return "ok", detail
    return fn


def _kalshi(series: str):
    def fn():
        from .benchmarks import Kalshi, kalshi_distribution, kalshi_event_date
        k = Kalshi()
        ev = k.events(series)
        if not ev:
            return "fail", k.last_error or "no open events"
        dated = sorted((kalshi_event_date(e.get("event_ticker", "")), e) for e in ev
                       if kalshi_event_date(e.get("event_ticker", "")))
        if not dated:
            return "warn", f"{len(ev)} open events, none for a 4pm close: " + ", ".join(e.get("event_ticker", "?") for e in ev[:4])
        d, e = dated[0]
        mk = e.get("markets") or []
        strikes = [x.get("floor_strike") or x.get("cap_strike") for x in mk if x.get("floor_strike") or x.get("cap_strike")]
        mid = float(sorted(strikes)[len(strikes) // 2]) if strikes else 0
        dist = kalshi_distribution(mk, mid) if mid else None
        if not dist:
            keys = sorted((mk[0] if mk else {}).keys())
            return "warn", f"{e.get('event_ticker')}: {len(mk)} markets but no usable distribution; market fields: {keys}"
        return "ok", (f"{len(ev)} open events; {e.get('event_ticker')} ({d}): {dist['buckets']} buckets, "
                      f"median {dist['q50']:,.0f}, 90% {dist['q05']:,.0f}-{dist['q95']:,.0f}, book sums to {dist['book_total']}")
    return fn


def _equity_iv(p, sym: str):
    def fn():
        v = p.equity_atm_iv(sym)
        if not v:
            return "fail", getattr(p, "last_error", None) or "no option chain"
        return "ok", f"{100 * v['iv']:.1f}% a year, expiry {v.get('expiry')}"
    return fn


def _bhav_ivs(cal):
    def fn():
        import tempfile
        from .options.bhavcopy import latest_implied_vols
        with tempfile.TemporaryDirectory() as tmp:
            ivs = latest_implied_vols(tmp, cal.now().date())
        if not ivs:
            return "fail", "no bhavcopy in the last few days"
        stocks = [k for k, v in ivs.items() if v.get("kind") == "STO"]
        nifty = ivs.get("NIFTY")
        return "ok", (f"{len(stocks)} stocks; " + (f"NIFTY {100 * nifty['iv']:.1f}% ({nifty['date']}, expiry {nifty['expiry']})"
                                                  if nifty else "no NIFTY row"))
    return fn


def _nse_lists(spec):
    def fn():
        import tempfile
        from .data import nse_indices
        with tempfile.TemporaryDirectory() as tmp:
            r = nse_indices.resolve(spec, tmp, live=True)
        parts = [f"{i['label']} {i['count']} ({i['index']}{'' if i['source'] == 'nse' else ', ' + i['source']})" for i in r["info"]]
        bad = [i for i in r["info"] if i["source"] != "nse"]
        return ("warn" if bad else "ok"), "; ".join(parts) + f"; Bank Nifty members {len(r['banknifty'])}"
    return fn


def _fundamentals(p, sym: str):
    def fn():
        f = p.fundamentals(sym)
        n = len([k for k in f if k != "quarterly"])
        detail = f"{n} fields" + (f", {len(f.get('quarterly', {}))} quarterly series" if f.get("quarterly") else "")
        if n >= 10:
            return "ok", detail + (f" ({f['longName']})" if f.get("longName") else "")
        return ("warn" if n else "fail"), detail + " (Yahoo sent little or nothing)"
    return fn


def _stream(symbols: list[str], seconds: float):
    def fn():
        from .data.stream import YahooStream
        st = YahooStream()
        st.watch(symbols)
        t0 = time.time()
        while time.time() - t0 < seconds:
            if all(st.last(x) for x in symbols):
                break
            time.sleep(0.5)
        status = st.status()
        got = [x for x in symbols if st.last(x)]
        st.close()
        if got:
            prices = ", ".join(f"{x} {st.last(x)['price']:,.2f}" for x in got)
            return "ok", f"{len(got)}/{len(symbols)} symbols ticking: {prices}"
        if status["connected"]:
            return "warn", f"connected but no ticks in {seconds:.0f}s (are the markets closed?)"
        return "fail", "could not connect"
    return fn


# ---------------------------------------------------------- NSE, Upstox ----
def _chain(client, label: str):
    def fn():
        oc = client.option_chain("NIFTY")
        if not oc:
            err = getattr(client, "last_error", None)
            return "fail", f"no answer from {label}" + (f": {err}" if err else "")
        rows = oc["rows"]
        with_iv = sum(1 for r in rows if r.get("ce_iv") or r.get("pe_iv"))
        return "ok", f"{len(rows)} strikes ({with_iv} with IV), expiry {oc['expiry']}, spot {oc['spot']:,.1f}"
    return fn


def _flows(nse):
    def fn():
        f = nse.fii_dii()
        if not f:
            return "fail", "no answer"
        parts = [f"{k.split('_')[0].upper()} {v:+,.0f} cr" for k, v in f.items() if k.endswith("_net")]
        return "ok", f"{f.get('date')}: " + ", ".join(parts)
    return fn


def bhavcopy_url(d) -> str:
    """NSE's end-of-day F&O file (UDiFF format, every contract's prices and OI)."""
    return f"https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{d:%Y%m%d}_F_0000.csv.zip"


def _bhavcopy(cal):
    """The latest F&O bhavcopy from NSE's archive: real end-of-day option prices
    for backtesting the options desk (archives may be reachable where the live
    API is not)."""
    def fn():
        import io
        import zipfile

        from .data.live import NSEClient
        now = cal.now()
        d = now.date() if cal.is_trading_day(now.date()) and now.hour >= 20 else cal.previous_trading_day(now.date())
        days = []
        for _ in range(4):  # the newest file appears in the evening; holidays have none
            days.append(d)
            d = cal.previous_trading_day(d)
        last = "no file found"
        with httpx.Client(headers=NSEClient.HEADERS, timeout=20, follow_redirects=True) as c:
            for d in days:
                r = c.get(bhavcopy_url(d))
                if r.status_code != 200:
                    last = f"HTTP {r.status_code} for {d}"
                    continue
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    text = z.read(z.namelist()[0]).decode("utf-8", "replace")
                lines = text.splitlines()
                return "ok", (f"{d}: {len(lines) - 1:,} contracts ({len(r.content) / 1e6:.1f} MB zipped); "
                              f"columns {lines[0][:300]}")
        return "fail", last
    return fn


# ----------------------------------------------------------------- news ----
def _feed(url: str) -> int:
    import feedparser
    r = httpx.get(url, timeout=12, follow_redirects=True,
                  headers={"User-Agent": "Mozilla/5.0 (QuantScreener news reader)"})
    r.raise_for_status()
    return len(feedparser.parse(r.content).entries)


def _news(feeds: dict[str, str]):
    def fn():
        def one(kv):
            try:
                return kv[0], _feed(kv[1])
            except Exception:
                return kv[0], 0
        with ThreadPoolExecutor(8) as ex:
            got = dict(ex.map(one, feeds.items()))
        ok = [k for k, n in got.items() if n]
        bad = [k for k, n in got.items() if not n]
        detail = f"{len(ok)}/{len(got)} feeds, {sum(got.values())} headlines" + (f"; failed: {', '.join(bad)}" if bad else "")
        status = "ok" if len(ok) >= max(1, len(got) // 2) else "warn" if ok else "fail"
        return status, detail
    return fn


# ------------------------------------------------------------------ LLM ----
def _grok(s):
    def fn():
        from .llm.client import ACCOUNT_ERRORS
        base, head = s.xai_base_url.rstrip("/"), {"Authorization": f"Bearer {s.xai_api_key}"}
        r = httpx.get(f"{base}/models", headers=head, timeout=15)
        if r.status_code != 200:
            return "fail", f"HTTP {r.status_code}: {r.text[:160]}"
        ids = [m.get("id") for m in r.json().get("data", []) if m.get("id")]
        # xAI lists its models to an account without credit too: only a real call, one word long, shows that
        model = s.xai_fast_model if s.xai_fast_model in ids else s.xai_model
        c = httpx.post(f"{base}/chat/completions", headers=head, timeout=60,
                       json={"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Hi"}]})
        if c.status_code in ACCOUNT_ERRORS:
            return "fail", f"{ACCOUNT_ERRORS[c.status_code]} (HTTP {c.status_code}): no AI news scoring or fair-value checks until that is fixed at console.x.ai"
        if c.status_code >= 500 or c.status_code == 429:
            return "warn", f"key works, but a test call got HTTP {c.status_code}: {c.text[:120]}"
        if s.xai_model in ids:
            if s.xai_fast_model and s.xai_fast_model not in ids:
                return "warn", f"key works; {s.xai_model} available, but fast model {s.xai_fast_model} is not (set XAI_FAST_MODEL)"
            fast = f", fast model {s.xai_fast_model}" if s.xai_fast_model else ""
            return "ok", f"key works; {s.xai_model} available{fast}"
        return "warn", f"key works, but {s.xai_model} is not listed (have: {', '.join(ids[:8])}); set XAI_MODEL"
    return fn


def _claude(s):
    def fn():
        import anthropic
        m = anthropic.Anthropic(api_key=s.anthropic_api_key).models.retrieve(s.anthropic_model)
        return "ok", f"key works; {m.id} available"
    return fn


# --------------------------------------------------------------- alerts ----
def _alerts(s, send: bool):
    def fn():
        from .notify.channels import Notifier
        n = Notifier(s)
        configured = [c for c in n.channels if c != "browser"]
        if not configured:
            return "off", "no phone channel set (NTFY_TOPIC, Telegram, email or webhook); browser alerts only"
        if not send:
            return "ok", f"configured: {', '.join(configured)} (add --test-alert to send a test message)"
        delivered = [c for c in n.send("QuantScreener test alert",
                                       "If you can read this, alerts reach you.", tags=["white_check_mark"])
                     if c != "browser"]
        missing = [c for c in configured if c not in delivered]
        if missing:
            return "fail", f"sent via {', '.join(delivered) or 'nothing'}; failed: {', '.join(missing)}"
        return "ok", f"test alert sent via {', '.join(delivered)}"
    return fn


def _stock(m) -> str:
    """A well-known stock of the market, as a Yahoo symbol."""
    for sym in ("RELIANCE", "AAPL"):
        if sym in m.universe:
            return m.ysym(sym)
    return m.ysym(next(iter(m.universe)))


# ------------------------------------------------------------------ run ----
def run(settings=None, markets=None, stream_seconds: float = 30.0, test_alert: bool = False,
        log=print) -> list[dict]:
    from .config import get_settings
    from .data.live import LiveProvider, NSEClient
    from .markets import get_markets
    from .news.engine import FEEDS_IN, FEEDS_US

    s = settings or get_settings()
    ms = get_markets(s, markets)
    c = Check(log)
    if log:
        log(f"Checking data sources for {', '.join(m.index_name for m in ms.values())} "
            f"(DATA_MODE={s.data_mode}; caches bypassed)\n")
    # fresh downloads: no disk cache, no stream, no NSE inside the provider
    p = LiveProvider(settings=s, cache_dir="", stream=False, nse=False, upstox=False)
    for m in ms.values():
        g = m.id
        c.probe(g, f"{m.index_name} daily (Yahoo)", _history(p, m.index_symbol, "1d", "10y", 1000))
        c.probe(g, f"{m.index_name} 5-minute (Yahoo)", _history(p, m.index_symbol, "5m", "60d", 600, m.cal))
        c.probe(g, f"{m.vix_name} (Yahoo)", _history(p, m.vix_symbol, "1d", "1y", 100))
        sym = _stock(m)
        c.probe(g, f"{sym} daily (Yahoo)", _history(p, sym, "1d", "2y", 300))
        c.probe(g, f"{sym} fundamentals (Yahoo)", _fundamentals(p, sym))
    syms = [m.index_symbol for m in ms.values()] + [_stock(m) for m in ms.values()]
    c.probe("stream", "Streaming quotes (Yahoo)", _stream(syms, stream_seconds))
    if any(m.has_options for m in ms.values()):
        nse = NSEClient()
        c.probe("nse", "Nifty option chain (NSE website)", _chain(nse, "NSE"))
        c.probe("nse", "FII/DII flows (NSE website)", _flows(nse))
        india = next(m for m in ms.values() if m.has_options)
        c.probe("archive", "F&O bhavcopy (NSE archive)", _bhavcopy(india.cal))
        if s.upstox_analytics_token:
            from .data.upstox import UpstoxClient
            c.probe("upstox", "Nifty option chain (Upstox)", _chain(UpstoxClient(s.upstox_analytics_token), "Upstox"))
        else:
            c.probe("upstox", "Nifty option chain (Upstox)",
                    lambda: ("off", "UPSTOX_ANALYTICS_TOKEN not set (only needed where NSE is blocked)"))
    from .benchmarks import INDICES
    for m in ms.values():
        for name, ysym, _, vix, series in INDICES.get(m.id, []):
            if ysym != m.index_symbol:
                c.probe("benchmarks", f"{name} daily (Yahoo)", _history(p, ysym, "1d", "5y", 1000))
            if vix != m.vix_symbol:
                c.probe("benchmarks", f"{vix} (Yahoo)", _history(p, vix, "1d", "1y", 100))
            if series:
                c.probe("benchmarks", f"Kalshi {name} range markets", _kalshi(series))
        if m.id == "US":
            c.probe("benchmarks", "^VIX1D (Yahoo)", _history(p, "^VIX1D", "1d", "1y", 100))
            c.probe("benchmarks", f"{_stock(m)} option implied vol (Yahoo)", _equity_iv(p, _stock(m)))
    if "IN" in ms:
        c.probe("benchmarks", "Stock and index implied vols (NSE bhavcopy)", _bhav_ivs(ms["IN"].cal))
        from .data import nse_indices
        if nse_indices.is_segment_spec(getattr(s, "universe", "segments")):
            c.probe("benchmarks", "NSE index lists (large, mid, small caps)", _nse_lists(getattr(s, "universe", "segments")))
    for m in ms.values():
        c.probe("news", f"News feeds ({m.id})", _news(FEEDS_US if m.id == "US" else FEEDS_IN))
    c.probe("llm", "Grok (xAI)", _grok(s) if s.xai_api_key else lambda: ("off", "XAI_API_KEY not set"))
    c.probe("llm", "Claude (Anthropic)", _claude(s) if s.anthropic_api_key else lambda: ("off", "ANTHROPIC_API_KEY not set"))
    c.probe("alerts", "Phone alerts", _alerts(s, test_alert))
    # dates that are typed in by hand and need a yearly update
    from .data import events
    from .data.base import nse_holidays_on_file, now_ist
    today = now_ist().date()
    if "IN" in ms:
        c.probe("calendar", "NSE holidays on file", lambda: nse_holidays_on_file(today))
    c.probe("calendar", "Scheduled events on file", lambda: events.coverage(today))
    c.probe("security", "Dashboard password",
            lambda: ("ok", "APP_PASSWORD is set") if s.app_password else ("warn", "APP_PASSWORD is empty"))

    if log:
        n = {k: sum(r["status"] == k for r in c.rows) for k in MARK}
        log(f"\n{n['ok']} OK, {n['warn']} warnings, {n['fail']} failed, {n['off']} not configured")
        groups = []
        for r in c.rows:
            g = "yahoo" if r["group"] in ms else r["group"]
            needs = r["status"] == "fail" or (g in ("security", "calendar") and r["status"] == "warn")
            if needs and g in HINTS and g not in groups:
                groups.append(g)
        nse_ok = any(r["group"] == "upstox" and r["status"] == "ok" for r in c.rows)
        for g in groups:
            if g == "nse" and nse_ok:
                continue  # Upstox already covers the option chain
            log(f"* {HINTS[g]}")
    return c.rows
