/* QuantScreener dashboard. Plain JS + TradingView lightweight-charts (Apache-2.0). */
"use strict";
const LC = window.LightweightCharts;
// The selected market's labels and formats (replaced from /api/markets on load).
let MK = { id: "IN", name: "India", exchange: "NSE", index_symbol: "^NSEI", index_name: "Nifty 50", currency_symbol: "₹",
  locale: "en-IN", tz: "Asia/Kolkata", tz_label: "IST", has_options: true, bars_per_session: 75 };
let MARKETS = [];
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const C = {
  surface: css("--surface-1"), text: css("--text-secondary"), grid: css("--grid"), axis: css("--axis"),
  s1: css("--series-1"), s2: css("--series-2"), s3: css("--series-3"), up: css("--good"), down: css("--critical"),
  // Opaque composites of the forecast hue over the surface (≈10% and ≈25% washes).
  // Opaque fills let stacked area series paint a band without double-blending.
  band90: "#1c242e", band50: "#1f344b",
};
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (x) => (x === null || x === undefined || Number.isNaN(Number(x))) ? null : Number(x);
const fmt = (x, d) => { x = num(x); if (x === null) return "–"; if (d === undefined) d = Math.abs(x) < 1000 ? 2 : 0;
  return x.toLocaleString(MK.locale, { minimumFractionDigits: d, maximumFractionDigits: d }); };
const rankNo = (x) => { x = num(x); return fmt(x === null ? null : Math.floor(x), 0); }; // a rank, rounded down: 69.6 is under the 70 a stock must keep
const pct = (x, d = 2) => { x = num(x); if (x === null) return "–"; const s = x.toFixed(d); return Number(s) === 0 ? `${s.replace("-", "")}%` : `${x > 0 ? "+" : ""}${s}%`; };
const pp = (x) => { x = num(x); return x === null ? "–" : `${Math.round(100 * x)}%`; };
const tnum = (t) => { t = num(t); return t === null ? "–" : `${t > 0 ? "+" : t < 0 ? "−" : ""}${Math.abs(t).toFixed(1)}`; }; // a t-statistic
const cls = (x) => (num(x) === null ? "muted" : x > 0 ? "up" : x < 0 ? "down" : "muted");
const money = (x, d = 0, cur = MK.currency_symbol) => { x = num(x); return x === null ? "–" : `${x < 0 ? "−" : ""}${cur}${fmt(Math.abs(x), d)}`; };
const inr = (x, d = 0) => money(x, d, "₹"); // options and FII/DII flows are India-only
const when = (iso, withDate = true, m = MK) => iso ? new Date(iso).toLocaleString(m.locale, { timeZone: m.tz,
  ...(withDate ? { day: "numeric", month: "short" } : {}), hour: "numeric", minute: "2-digit" }) : "–";
// lightweight-charts draws UTC; shift each timestamp by the exchange's UTC offset
// at that instant, so axes read in IST or ET (with US daylight saving).
const tzParts = {}, offCache = new Map();
function tzOffset(t, tz = MK.tz) {
  const key = `${tz}|${Math.floor(t / 3600)}`; // offsets only change on the hour
  let v = offCache.get(key);
  if (v === undefined) {
    tzParts[tz] ??= new Intl.DateTimeFormat("en-US", { timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit",
      day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const p = Object.fromEntries(tzParts[tz].formatToParts(new Date(t * 1000)).map((x) => [x.type, x.value]));
    v = (Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - Math.floor(t) * 1000) / 1000;
    offCache.set(key, v);
  }
  return v;
}
const shift = (t) => t + tzOffset(t);
const localDate = (t) => new Date(shift(t) * 1000).toISOString().slice(0, 10);
const mq = (path) => `${path}${path.includes("?") ? "&" : "?"}market=${encodeURIComponent(MK.id)}`;

// Static mode: the published website (GitHub Pages) reads snapshot files that a
// scheduled job writes, e.g. /api/forecast?market=IN -> api/forecast-IN.json.
const STATIC = document.documentElement.dataset.static === "1";
const staticPath = (path) => {
  const u = new URL(path, "http://x");
  const m = u.searchParams.get("market");
  return `api/${u.pathname.replace(/^\/api\//, "").replace(/\//g, "_")}${m ? "-" + m : ""}.json?v=${Math.floor(Date.now() / 60000)}`;
};

async function api(path, opts) {
  if (STATIC && opts && opts.method && opts.method !== "GET") throw new Error("not available on the published site");
  const r = await fetch(STATIC ? staticPath(path) : path, opts);
  if (!r.ok) { const e = new Error(`${r.status}`); e.status = r.status; e.body = await r.text(); throw e; }
  return r.json();
}

/* ---------------- charts ---------------- */
function makeChart(el, { timeVisible = true } = {}) {
  const chart = LC.createChart(el, {
    autoSize: true,
    layout: { background: { type: "solid", color: C.surface }, textColor: C.text, fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif' },
    grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
    rightPriceScale: { borderColor: C.axis },
    timeScale: { borderColor: C.axis, timeVisible, secondsVisible: false, rightOffset: 3 },
    crosshair: { mode: LC.CrosshairMode.Normal },
    localization: { priceFormatter: (p) => fmt(p) },
  });
  const area = (fill) => chart.addAreaSeries({ topColor: fill, bottomColor: fill, lineColor: "rgba(0,0,0,0)", lineWidth: 1,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  // Paint order (later = on top): 95% → 75% → 25% → 5% mask, which leaves the
  // 90% band light, the 50% band darker, and the surface below the 5% quantile.
  const bands = { q95: area(C.band90), q75: area(C.band50), q25: area(C.band90), q05: area(C.surface) };
  const median = chart.addLineSeries({ color: C.s1, lineWidth: 2, priceLineVisible: false, lastValueVisible: true, crosshairMarkerRadius: 4 });
  const candles = chart.addCandlestickSeries({ upColor: C.up, downColor: C.down, borderVisible: false, wickUpColor: C.up,
    wickDownColor: C.down, priceLineVisible: true, priceLineColor: C.axis });
  return { chart, bands, median, candles };
}

function dedupe(rows) { // keep the last row per time (data feeds sometimes repeat today's bar)
  const m = new Map(); for (const r of rows) m.set(r.time, r); return [...m.values()];
}
function setForecast(ch, candles, path, timeKey) {
  candles = dedupe(candles);
  ch.candles.setData(candles);
  const last = candles[candles.length - 1];
  if (last) { const dec = last.close >= 1000 ? 0 : 2; ch.chart.applyOptions({ localization: { priceFormatter: (p) => fmt(p, dec) } }); }
  const series = { q05: [], q25: [], q50: [], q75: [], q95: [] };
  if (last && path.length && path[0][timeKey] !== last.time) {
    for (const k in series) series[k].push({ time: last.time, value: last.close }); // the cone starts at the spot
  }
  for (const p of path) for (const k in series) series[k].push({ time: p[timeKey], value: p[k] });
  for (const k of ["q05", "q25", "q75", "q95"]) ch.bands[k].setData(series[k]);
  ch.median.setData(series.q50);
}

function bindReadout(ch, el) {
  ch.chart.subscribeCrosshairMove((param) => {
    if (!param.time || !param.seriesData) { el.textContent = ""; return; }
    const c = param.seriesData.get(ch.candles);
    const m = param.seriesData.get(ch.median);
    if (c) { el.textContent = `O ${fmt(c.open)}  H ${fmt(c.high)}  L ${fmt(c.low)}  C ${fmt(c.close)}`; return; }
    if (m) {
      const g = (k) => param.seriesData.get(ch.bands[k])?.value;
      el.textContent = `Median ${fmt(m.value)} · 50% ${fmt(g("q25"))}–${fmt(g("q75"))} · 90% ${fmt(g("q05"))}–${fmt(g("q95"))}`;
    }
  });
}

const pendingFit = new Set();
function fitOnce(ch, el) {
  if (ch.fitted) return;
  if (!el.offsetWidth) { pendingFit.add([ch, el]); return; }
  ch.chart.timeScale().fitContent(); ch.fitted = true;
}
function flushFits() {
  for (const item of [...pendingFit]) { const [ch, el] = item; if (el.offsetWidth) { pendingFit.delete(item); ch.fitted = false; fitOnce(ch, el); } }
}

let charts = {};
function ensureCharts() {
  if (charts.intraday) return;
  charts.intraday = makeChart($("chart-intraday"));
  charts.daily = makeChart($("chart-daily"), { timeVisible: false });
  bindReadout(charts.intraday, $("ro-intraday"));
  bindReadout(charts.daily, $("ro-daily"));
}

/* An AI's text: bold, links and bullets are drawn, everything else stays plain text. */
function prose(text) {
  const inline = (t) => esc(t).replace(/\[\[?([^\[\]]{1,60})\]?\]\((https?:\/\/[^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)/g, (_, n, url) => ` <a href="${url}" target="_blank" rel="noopener noreferrer">[${n}]</a>`)
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>");
  const out = []; let list = [];
  const flush = () => { if (list.length) out.push(`<ul>${list.map((t) => `<li>${inline(t)}</li>`).join("")}</ul>`); list = []; };
  for (const line of String(text).split(/\n+/).map((x) => x.trim()).filter(Boolean)) {
    const b = line.match(/^(?:[-•*]|\d+[.)])\s+(.*)$/);
    if (b) list.push(b[1]); else { flush(); out.push(`<p>${inline(line.replace(/^#+\s*/, ""))}</p>`); }
  }
  flush();
  return out.join("");
}

/* ---------------- Index forecast view ---------------- */
// a scheduled event (rate decision, inflation or jobs report, Budget): name and local time
const evShort = (e) => { const w = String(e.when).split(" "); return `${String(e.name).replace(/ \(.*\)$/, "")} (${w[0]} ${w[w.length - 1]})`; };
const evTag = (e) => `<span class="tag ev" title="${esc(e.name)}, ${esc(e.when)} ${esc(MK.tz_label)}"><span class="dot warn"></span>${esc(evShort(e))}</span>`;

function tile(el, row, evs = [], open = null, shut = false) {
  if (!row) { el.innerHTML = ""; return; }
  // every event that lands before this close is inside the outcome, but not inside the bands
  const before = evs.filter((e) => e.session <= row.date);
  el.innerHTML = `
    <div class="label">${esc(row.name)} · ${dayOf(row.date, { weekday: "short", day: "numeric", month: "short" })}</div>
    <div class="value">${fmt(row.median, 0)} <span class="${cls(row.median_change_pct)}" style="font-size:14px">${pct(row.median_change_pct)}</span></div>
    <div class="meta">50%: ${fmt(row.low50, 0)}–${fmt(row.high50, 0)} · 90%: ${fmt(row.low90, 0)}–${fmt(row.high90, 0)}</div>
    <div class="prob"><span>P(up) ${pp(row.p_up)}</span><span class="meter" role="img" aria-label="Probability up ${pp(row.p_up)}"><span style="width:${100 * row.p_up}%"></span></span></div>` +
    (open && open.date === row.date ? `<div class="meta" title="Estimated from what overseas markets did since the last close. Whoever buys at the open pays the opening price, so only the rest of the move can be earned.">Likely open ${fmt(open.level, 0)} <span class="${cls(open.gap_pct)}">${pct(open.gap_pct)}</span> (50%: ${fmt(open.low50, 0)}–${fmt(open.high50, 0)}) · left after the open <b class="${cls(open.left_pct)}">${pct(open.left_pct)}</b></div>`
      : shut ? `<div class="meta">Counted from the last close: whatever happens overnight will be in the opening price before anyone can trade.</div>` : "") +
    (before.length ? `<div class="meta ev-line" title="Scheduled events before this close. The bands do not include them; option prices do."><span class="dot warn"></span>Before this close: ${esc(before.map(evShort).join(", "))}</div>` : "");
}

function renderIndex(fc, cues, flows, news) {
  ensureCharts();
  const spotCue = (cues || []).find((c) => c.symbol === MK.index_symbol);
  $("spot").textContent = fmt(fc.spot, 1);
  $("spot-delta").textContent = spotCue ? pct(spotCue.change_pct) : ""; $("spot-delta").className = `delta ${cls(spotCue?.change_pct)}`;
  $("spot-meta").textContent = fc.market_open || !fc.daily ? `Last bar ${when(fc.last_bar)} ${MK.tz_label}` : `Official close, ${dayOf(fc.daily.base_date, { weekday: "short", day: "numeric", month: "short" })}`;
  const rows = fc.headline?.rows || [];
  const evs = fc.events || [];
  ["h0", "h1", "h2"].forEach((id, i) => tile($(id), rows[i], evs, i ? null : fc.open, !i && !fc.market_open));

  if (fc.intraday) {
    const cand = fc.intraday.history.map((b) => ({ time: shift(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
    const path = fc.intraday.path.map((p) => ({ ...p, t: shift(p.t) }));
    setForecast(charts.intraday, cand, path, "t");
    fitOnce(charts.intraday, $("chart-intraday"));
  }
  if (fc.daily) {
    const cand = fc.daily.history.map((b) => ({ time: localDate(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
    const path = fc.daily.path.map((p) => ({ ...p, d: p.date }));
    setForecast(charts.daily, cand, path, "d");
    fitOnce(charts.daily, $("chart-daily"));
    const spot = fc.spot || fc.daily.base_close;
    $("tbl-path").innerHTML = `<thead><tr><th>Session</th><th>Median</th><th>Change</th><th>50% band</th><th>90% band</th><th>P(up)</th></tr></thead><tbody>` +
      fc.daily.path.map((p) => `<tr><td>${dayOf(p.date, { weekday: "short", day: "numeric", month: "short" })}${p.label ? ` <span class="muted">(${esc(p.label)})</span>` : ""}${evs.filter((e) => e.session === p.date).map((e) => `<br>${evTag(e)}`).join("")}</td><td>${fmt(p.q50, 0)}</td>
        <td class="${cls(p.q50 - spot)}">${pct(100 * (p.q50 / spot - 1))}</td><td>${fmt(p.q25, 0)}–${fmt(p.q75, 0)}</td>
        <td>${fmt(p.q05, 0)}–${fmt(p.q95, 0)}</td><td>${pp(p.p_up)}</td></tr>`).join("") + "</tbody>";
  }
  // only the next session has a view of its own; later ones carry it on
  const sk = [...Object.entries(fc.intraday?.skill || {}).map(([h, m]) => ({ name: testName(`intraday_h${h}bars`), ...m })),
    ...(fc.daily?.skill?.[1] ? [{ name: "Next session's close, from the last one", ...fc.daily.skill[1] }] : [])];
  $("tbl-skill").innerHTML = `<thead><tr><th class="l">Forecast of</th><th>Edge used</th><th>Direction right</th><th title="Rank correlation of the forecast with what happened">Correlation</th><th title="Under 100%: better than forecasting no change">Error against no change</th></tr></thead><tbody>` +
    sk.map((r) => `<tr><td class="l">${esc(r.name)}</td><td>${pp(r.shrink)}</td><td>${r.shrink > 0 ? pp(r.val_hit_rate) : "–"}</td>
      <td>${fmt(r.val_ic, 3)}</td><td>${pp(r.val_mse_vs_zero)}</td></tr>`).join("") + "</tbody>";

  $("tbl-cues").innerHTML = `<thead><tr><th>Market</th><th>Last</th><th>Change</th></tr></thead><tbody>` + (cues || []).map((c) =>
    `<tr><td>${esc(c.name)}</td><td>${fmt(c.price)}</td><td class="${cls(c.change_pct)}">${pct(c.change_pct)}</td></tr>`).join("") + "</tbody>";
  $("flows").hidden = MK.id !== "IN";
  $("flows").textContent = flows ? `FII net ${inr(flows.fii_net)} cr · DII net ${inr(flows.dii_net)} cr (${flows.date || "latest"})` : "FII/DII flows unavailable";
  if (news) {
    const s = news.sentiment;
    $("sent-sub").innerHTML = `Aggregate sentiment <b class="${cls(s.score)}">${s.score >= 0 ? "+" : ""}${s.score.toFixed(2)}</b> (−1 to +1, confidence ${pp(s.confidence)}, ${s.n} headlines). ` + (s.tilt ? "It nudges the 1-day median by up to 0.15σ." : "Most were scored by word lists, which can't judge what matters, so this doesn't touch the forecast.");
    $("brief").innerHTML = news.brief ? `<p class="muted small">Written by Grok from live web and X search on ${when(news.brief.at)} ${esc(MK.tz_label)}</p>${prose(news.brief.text)}` :
      `<p class="muted">${esc(news.no_brief || "")} The latest headlines:</p><ul>${news.items.slice(0, 6).map((i) => `<li>${esc(i.title)}</li>`).join("")}</ul>`;
  }
}

/* ---------------- Options ---------------- */
function renderOptions(o) {
  if (!o || o.error) {
    $("opt-tiles").innerHTML = `<div class="card empty">${esc(o?.error || "Option chain not loaded yet.")}</div>`;
    return;
  }
  const s = o.summary;
  const t = (label, value, meta) => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
  $("opt-tiles").innerHTML =
    t("Expiry", esc(s.expiry), `${(s.t_years * 365).toFixed(1)} days left · source ${esc(s.source)}`) +
    t("Put-call ratio (OI)", fmt(s.pcr_oi, 2), esc(s.oi_bias)) +
    t("Max pain", fmt(s.max_pain, 0), `ATM ${fmt(s.atm_strike, 0)} · straddle ${fmt(s.atm_straddle, 1)}`) +
    t("Expected move to expiry", `±${fmt(o.implied_sd_points, 0)}`, `Implied (ATM IV ${pp(s.atm_iv)}) vs model ±${fmt(o.model_sd_points, 0)}`);
  const dk = o.desk || {};
  const bt = dk.backtest || {};
  const deskNote = " The ranking takes no view on direction: it places our range where the option prices put the Nifty and asks only whether they expect too much movement or too little." +
    (dk.shut ? " The market is shut, so these are the last closing prices; the options open at new ones." : "") +
    (dk.max_sessions ? (dk.active ? ` The paper desk trades this expiry (${dk.sessions_to_expiry} session${dk.sessions_to_expiry === 1 ? "" : "s"} away).`
    : ` The paper desk is waiting: it trades only expiries 1-${dk.max_sessions} sessions away (this one: ${dk.sessions_to_expiry}).`) : "") +
    ((dk.events || []).length ? ` Before expiry: ${dk.events.map((e) => `${e.name} (${e.when} ${MK.tz_label})`).join("; ")}. Option prices include these events; the forecast's range does not.` : "");
  const proven = bt.t_stat >= 2, month = (d) => dayOf(d, { month: "long", year: "numeric" });
  const verdict = `<span style="display:block;margin-bottom:6px">` + (!bt.trades ? "<b>No proven edge.</b> How this ranking did on NSE's real closing prices is worked out once a day and shown here. " : `<b>${proven ? "It made money on real prices." : "No proven edge."}</b> On NSE's closing prices from ${month(bt.start)} to ${month(bt.end)}, taking the top of this list ${dk.max_sessions ? `1-${dk.max_sessions} sessions before expiry ` : ""}made ` +
    `${inr(bt.avg_realised)} a trade against ${inr(bt.avg_expected)} expected, ${pct(bt.return_on_risk == null ? null : 100 * bt.return_on_risk, 1)} on the money at risk (${bt.trades} trades, t ${tnum(bt.t_stat)}${proven ? "" : ": could be luck"}). `) +
    (proven ? "" : "Use it to see whether options are dear or cheap, not as a reason to trade.") + "</span>";
  $("opt-sub").innerHTML = verdict + esc(`${o.vol_view}.${o.range90 ? ` Our 90% range at expiry: ${fmt(o.range90[0], 0)}–${fmt(o.range90[1], 0)}.` : ""} Lot size ${o.lot_size}.${deskNote} ` +
    `Support (put OI): ${s.support.map((x) => fmt(x.strike, 0)).join(", ")} · Resistance (call OI): ${s.resistance.map((x) => fmt(x.strike, 0)).join(", ")}.`);
  $("tbl-strats").innerHTML = `<thead><tr><th>Strategy</th><th class="l">View</th><th class="l">Legs</th><th>Net premium / lot</th><th>Expected P&amp;L / lot</th>
    <th>P(profit)</th><th>Max loss / lot</th><th>Max profit / lot</th><th>EV / risk</th><th class="l">Breakevens</th></tr></thead><tbody>` +
    o.strategies.map((x) => `<tr><td>${esc(x.name)}</td><td class="l muted">${esc(x.view)}</td>
      <td class="l">${x.legs.map((l) => `${l.side} ${fmt(l.strike, 0)} ${l.type}E @ ${fmt(l.premium, 1)}`).join("<br>")}</td>
      <td>${inr(x.net_premium_per_lot)}</td><td class="${cls(x.expected_pnl_per_lot)}">${inr(x.expected_pnl_per_lot)}</td>
      <td>${pp(x.prob_profit)}</td><td>${inr(x.max_loss_per_lot)}</td><td>${x.max_profit_per_lot === null ? "unlimited" : inr(x.max_profit_per_lot)}</td>
      <td>${x.ev_to_risk === null ? "–" : fmt(x.ev_to_risk, 2)}</td><td class="l">${x.breakevens.map((b) => fmt(b, 0)).join(", ")}</td></tr>`).join("") + "</tbody>";
  const rows = o.chain || [];
  const maxOI = Math.max(1, ...rows.map((r) => Math.max(r.ce_oi, r.pe_oi)));
  const atm = s.atm_strike;
  $("oi").innerHTML = rows.slice().reverse().map((r) => `<div class="oi-row${r.strike === atm ? " atm" : ""}" title="Strike ${fmt(r.strike, 0)}: put OI ${fmt(r.pe_oi, 0)}, call OI ${fmt(r.ce_oi, 0)}">
      <div class="oi-left"><div class="oi-bar" style="width:${(100 * r.pe_oi) / maxOI}%"></div></div>
      <div class="strike">${fmt(r.strike, 0)}</div>
      <div class="oi-right"><div class="oi-bar" style="width:${(100 * r.ce_oi) / maxOI}%"></div></div></div>`).join("");
  $("tbl-chain").innerHTML = `<thead><tr><th>Call OI</th><th>Call IV</th><th>Call LTP</th><th>Strike</th><th>Put LTP</th><th>Put IV</th><th>Put OI</th></tr></thead><tbody>` +
    rows.map((r) => `<tr${r.strike === atm ? ' style="background:var(--surface-2)"' : ""}><td>${fmt(r.ce_oi, 0)}</td><td>${fmt(r.ce_iv, 1)}</td><td>${fmt(r.ce_ltp, 1)}</td>
      <td><b>${fmt(r.strike, 0)}</b></td><td>${fmt(r.pe_ltp, 1)}</td><td>${fmt(r.pe_iv, 1)}</td><td>${fmt(r.pe_oi, 0)}</td></tr>`).join("") + "</tbody>";
}

/* ---------------- Shared pieces of the stock pages ---------------- */
const statTile = (label, value, meta = "") => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
const small = (html) => `<br><span class="muted small">${html}</span>`;
const share = (x, d = 0) => (num(x) === null ? "–" : `${fmt(x, d)}%`); // already a percentage
const dayOf = (iso, opts = { day: "numeric", month: "short" }) => (iso ? new Date(`${String(iso).slice(0, 10)}T12:00:00Z`).toLocaleDateString(MK.locale, { timeZone: "UTC", ...opts }) : "–");
const longDay = (iso) => dayOf(iso, { weekday: "long", day: "numeric", month: "long" });
const range = (a, b) => (num(a) === null || num(b) === null ? "–" : `${fmt(a)}–${fmt(b)}`);
const groupOf = (x) => (x.group && x.group !== x.symbol ? esc(x.group) : '<span class="muted">–</span>'); // a stock of unknown industry is a group of its own
const plural = (n, one, many = one + "s") => `${fmt(n, 0)} ${Number(n) === 1 ? one : many}`;
const dot = (k) => `<span class="dot ${k === "crit" ? "crit" : k}"></span>`;
const dotTag = ([k, label], title = "") => `<span class="tag"${title ? ` title="${esc(title)}"` : ""}>${dot(k)}${esc(label)}</span>`;
const SEG_LABEL = { large: "Large cap", mid: "Mid cap", small: "Small cap" };
/* What each label means. What it was worth comes from the study (screen.labels). */
const LABELS = {
  "Buy list": ["good", "Top 10% of the ranking, with nothing against buying now"],
  "Good results": ["good", "The market has just liked its results (1.5 times the usual move or more), and it ranks in the top half"],
  "Wait": ["warn", "Top 10%, but it has just fallen heavily or the market disliked its last results"],
  "Hold": ["off", "Top 30%: kept if you own it. The model portfolio also buys here once better-ranked industries are full"],
  "Neutral": ["off", "The middle of the list: no view"],
  "Avoid": ["crit", "Bottom 30%: the group that lagged most reliably"],
  "Not rated": ["off", "No ranking that passed our tests covers it"],
};
const sigTag = (s) => dotTag([(LABELS[s] || ["off"])[0], String(s ?? "–").replace(/ candidate$/, "")], (LABELS[s] || [])[1] || "");
/* How far a result could be luck: |t| of 2 happens by chance about once in 20 tries. */
const sure = (t) => (num(t) === null ? "" : Math.abs(t) >= 3 ? "clear" : Math.abs(t) >= 2 ? "likely real" : "could be luck");
const CAUTION = { surveillance: "On NSE's surveillance list", damage: "Lasting damage in the news", fall: "Unexplained fall", news: "Bad news" };
const cautionTags = (r) => (r.cautions || []).map((c) => `<br><span class="tag ev" title="${esc(c.text)}">${dot("warn")}${esc(CAUTION[c.kind] || "Look twice")}</span>`).join("");
const why0 = (note) => esc(String(note || "").split(/[(.]| on heavy/)[0].trim()); // the short form of a reason to wait
const eventList = (evs, n = 9) => (evs || []).slice(0, n).map((e) => `<li><span class="muted">${dayOf(e.when)} · ${esc(e.kind === "sector" ? "its sector" : e.kind === "market" ? "the market" : e.kind === "filing" ? "filing" : (e.source || "news").replace(/^Google News.*/, "news"))}</span> ` +
  `${e.link ? `<a href="${esc(e.link)}" target="_blank" rel="noopener noreferrer">${esc(e.title)}</a>` : esc(e.title)}</li>`).join("");
const events = (evs, n) => { const li = eventList(evs, n); return li ? `<ul class="events">${li}</ul>` : ""; };
const rowOf = (sym) => (screen?.rows || []).find((r) => r.symbol === sym);
const emptyRow = (text) => `<tbody><tr><td class="l muted wrap">${text}</td></tr></tbody>`;
const stockCell = (x, extra = "") => `<td class="l"><b>${esc(x.symbol)}</b>${extra}${x.name ? small(esc(x.name)) : ""}</td>`;
const openRow = (x) => `<tr data-sym="${esc(x.symbol)}" tabindex="0">`;
const inSegments = (rows, cols, row) => { let last = null; return rows.map((x) => {
  const g = x.segment && x.segment !== last ? `<tr class="group"><td colspan="${cols}">${SEG_LABEL[x.segment] || esc(x.segment)}</td></tr>` : "";
  last = x.segment; return g + row(x); }).join(""); };
// any table row with a stock opens it, links inside the row excepted
const pick = (e) => (e.target.closest("a, th") ? null : e.target.closest("tr[data-sym]"));
document.querySelector("main").addEventListener("click", (e) => { const tr = pick(e); if (tr) openStock(tr.dataset.sym); });
document.querySelector("main").addEventListener("keydown", (e) => { const tr = e.key === "Enter" && pick(e); if (tr) openStock(tr.dataset.sym); });

/* ---------------- Daily picks ---------------- */
const STATE = { open: ["warn", "Open"], waiting: ["off", "Buys at the open"], sold: ["off", "Sold: fell out of the top 30%"], "no data": ["off", "No prices"], error: ["off", "Error"],
  "not entered": ["off", "Not entered"], target: ["good", "Target hit"], stop: ["crit", "Stopped out"], time: ["off", "Time was up"] };
const stateTag = (s) => dotTag(STATE[s] || ["off", s || "–"]);
let picks = null;
const usNote = () => `The same ranking was tested on the ${fmt(MK.universe_size, 0)} large US companies we follow and showed no edge: its top tenth did slightly worse than the average stock. ` +
  "So US stocks are listed with their facts and likely ranges, without a buy label, picks or a model portfolio.";
function renderPicks(p) {
  if (!p) return;
  picks = p;
  const L = p.latest, S = p.stats || {}, R = p.rules, iv = L?.index, ranked = L?.rule === "ranking", list = ranked ? L.picks : [];
  const fresh = list.filter((x) => !x.since).length;
  $("picks-more").hidden = !ranked; $("picks-pos").hidden = !p.rated;
  $("picks-tiles").innerHTML = !p.rated ? "" :
    statTile("On the list", ranked ? fmt(list.length, 0) : "–", ranked ? `${fresh} new, ${list.length - fresh} still on it from earlier lists<br>written ${when(L.made_at)} ${MK.tz_label}${L.before_open ? ", before the open" : ""}` : "the first list by the new ranking comes in the hour before the next open") +
    statTile(`${esc(MK.index_name)} next session`, iv ? pp(iv.p_up) + " up" : "–", iv ? `median ${fmt(iv.median, 0)}, 90% range ${fmt(iv.low90, 0)}–${fmt(iv.high90, 0)}` : "") +
    statTile("Open positions", fmt(S.open || 0, 0), S.open ? `average so far ${pct(S.open_avg_pct, 1)} after costs${S.open_beat_index_pct != null ? ` · ${fmt(S.open * S.open_beat_index_pct / 100, 0)} of ${fmt(S.open, 0)} ahead of the ${esc(MK.index_name)}` : ""}` : "none yet") +
    statTile("Made money after a month", S.day_21?.n ? share(S.day_21.won_pct) : "–", S.day_21?.n ? `${plural(S.day_21.n, "pick")} that old, average ${pct(S.day_21.avg_pct, 1)}. In the tests: 55%` : "no pick is a month old yet. In the tests: 55%");
  $("picks-title").textContent = !p.rated ? "No picks for US stocks" : ranked ? `Picks for ${longDay(L.date)}${p.is_today ? " (today)" : " (latest list)"}` : "Picks";
  $("picks-sub").innerHTML = !p.rated ? usNote() :
    `The best of the buy list, up to ${R.per_segment || R.max_picks} each of large, mid and small caps, no more than ${R.max_per_industry} from one industry, and none with a caution against it. ` +
    `Buy at that day's open or later in the day: there is no need to hurry at the bell, such stocks slipped 0.36% on average between the open and the close of the day they were bought. ` +
    `Keep it until a weekly review finds it outside the top ${100 - R.sell_under}% of the ranking (typically four to five months in the tests). There is no price target and no stop: over 13 years, a target and stop a few percent away earned nothing after costs. ` +
    `<b>These are odds, not promises:</b> more than 4 in 10 such stocks lost money over the following month. <span class="muted">Model output, not investment advice.</span>`;
  $("tbl-picks").innerHTML = !p.rated ? emptyRow("The screener still shows every US stock with its valuation, results date and likely range.") :
    !list.length ? emptyRow(ranked ? "No stock passed on this day. Sitting out is a decision too." : `The first list made by the new ranking is written in the hour before the next ${esc(MK.exchange)} open.`) :
    `<thead><tr><th class="l">Stock</th><th>Rank</th><th>Price</th><th class="l">On the list</th><th>Made money in the tests<br>1 month / 3 months</th><th>Likely range<br>in 1 month</th><th>Likely range<br>in 3 months</th><th class="l">Why</th><th>So far</th></tr></thead><tbody>` +
    inSegments(list, 9, (x) => `${openRow(x)}${stockCell(x)}<td><b>${rankNo(x.score)}</b></td><td>${fmt(x.price)}</td>
      <td class="l">${x.since ? `since ${dayOf(x.since)}` : dotTag(["good", "New"])}${x.kind === "Good results" ? small("good results: sold after 63 sessions") : ""}</td>
      <td>${share(x.win_21)} / ${share(x.win_63)}${x.giant ? small("one of the 100 most traded") : ""}</td><td>${range(x.low_21, x.high_21)}</td><td>${range(x.low_63, x.high_63)}</td>
      <td class="l wrap small" style="min-width:220px">${esc(x.why)}</td><td>${x.return_pct == null ? '<span class="muted">–</span>' : `<span class="${cls(x.return_pct)}">${pct(x.return_pct, 1)}</span>`}</td></tr>`) + "</tbody>";
  if (ranked) {
    const av = screen?.labels?.all?.Avoid?.["63"];
    $("picks-avoid-sub").textContent = `The bottom of each segment. In the tests the lowest 30% lagged the average stock by ${fmt(Math.abs(av?.excess_pct ?? 1.8), 1)}% over three months, the most reliable thing the ranking says. If you own one, look at it again.`;
    $("tbl-avoid").innerHTML = (L.avoid || []).length ? `<thead><tr><th class="l">Stock</th><th>Rank</th><th>Price</th><th>Past year</th><th>From 52-week high</th></tr></thead><tbody>` +
      inSegments(L.avoid, 5, (x) => `${openRow(x)}${stockCell(x)}<td>${rankNo(x.score)}</td><td>${fmt(x.price)}</td><td class="${cls(x.year_pct)}">${pct(x.year_pct, 0)}</td><td>${pct(x.from_high_pct, 0)}</td></tr>`) + "</tbody>" : emptyRow("None.");
    $("tbl-left").innerHTML = (L.left_out || []).length ? `<thead><tr><th class="l">Stock</th><th>Rank</th><th class="l">Why not</th></tr></thead><tbody>` +
      L.left_out.map((x) => `${openRow(x)}<td class="l"><b>${esc(x.symbol)}</b></td><td>${rankNo(x.score)}</td><td class="l wrap small">${esc(x.why)}</td></tr>`).join("") + "</tbody>" : emptyRow("Nothing was left out.");
  }
  const P = p.positions || [];
  $("picks-pos-sub").textContent = `Each stock counts once, from the first list it was on until the rule sells it, after ${fmt(0.25, 2)}% costs. Next to it: the ${MK.index_name} over the same days. The next weekly review is after the close on ${longDay(p.next_review)}.` +
    (S.closed ? ` ${plural(S.closed, "position")} closed: ${share(S.closed_won_pct)} made money, average ${pct(S.closed_avg_pct, 1)}.` : "");
  $("tbl-positions").innerHTML = P.length ? `<thead><tr><th class="l">Stock</th><th class="l">First on the list</th><th>Bought at</th><th>Now or sold at</th><th>Return</th><th>${esc(MK.index_name)}</th><th>Sessions</th><th class="l">State</th></tr></thead><tbody>` +
    P.map((x) => `${openRow(x)}${stockCell(x)}<td class="l">${dayOf(x.date)}${x.kind === "Good results" ? small("good results") : ""}</td><td>${fmt(x.entry)}</td><td>${fmt(x.exit)}${x.exit_date ? small(dayOf(x.exit_date)) : ""}</td>
      <td class="${cls(x.return_pct)}"><b>${pct(x.return_pct, 1)}</b></td><td class="${cls(x.index_pct)}">${pct(x.index_pct, 1)}</td><td>${fmt(x.sessions, 0)}</td><td class="l">${stateTag(x.status)}</td></tr>`).join("") + "</tbody>"
    : emptyRow("No positions yet: the first list opens them.");
  // lists from before the ranking came with a target and a stop
  const old = [...(L && !ranked ? [L] : []), ...(p.history || [])].flatMap((d) => d.picks.map((x) => ({ ...x, list: d.date }))), O = p.old_stats;
  $("picks-old").hidden = !old.length;
  if (old.length) {
    $("picks-hist-sub").textContent = `${plural(O?.picks ?? old.length, "pick")} made before the ranking, each with a target, a stop and a limit of 10 sessions. ` +
      (O?.closed ? `${O.closed} closed: ${share(O.won_pct)} made money, average ${pct(O.avg_pct, 1)}; ${O.hit_target} hit the target, ${O.hit_stop} the stop. ` : "") +
      "Over 13 years of prices that plan earned nothing after costs, so it was dropped. These lists are followed to their end and counted apart.";
    $("tbl-picks-hist").innerHTML = `<thead><tr><th class="l">Stock</th><th class="l">List of</th><th>Price then</th><th>Target</th><th>Stop</th><th>Return</th><th class="l">Outcome</th></tr></thead><tbody>` +
      old.map((x) => `${openRow(x)}${stockCell(x)}<td class="l">${dayOf(x.list)}</td><td>${fmt(x.price)}</td><td>${fmt(x.target)}</td><td>${fmt(x.stop)}</td><td class="${cls(x.return_pct)}">${pct(x.return_pct, 1)}</td>
        <td class="l">${stateTag(x.status)}${x.note ? small(esc(x.note)) : ""}</td></tr>`).join("") + "</tbody>";
  }
}

/* ---------------- Model portfolio ---------------- */
let pf = null, pfChart = null;
const CURVES = [["book", C.s1], ["Nifty 500", C.s2], ["average stock", C.s3]];
function renderPortfolio(p) {
  if (p) pf = p;
  if (!pf?.rated) return;
  const S = pf.stats, O = pf.orders, R = pf.rule, H = pf.holdings || [], T = pf.tested || {}, B = T.book || {}, live = pf.curve, last = (k) => { const v = live?.[k]; return v?.length && v[v.length - 1] != null ? v[v.length - 1] - 100 : null; };
  const pending = new Set(O?.pending || []), due = O && pending.size > 0;
  $("pf-tiles").innerHTML = statTile("Paper portfolio", S?.since ? pct(S.return_pct, 1) : "Not started", S?.since ? `since ${dayOf(S.since, { day: "numeric", month: "short", year: "numeric" })}, after costs<br>Nifty 500 ${pct(last("Nifty 500"), 1)} · Nifty 50 ${pct(last("Nifty 50"), 1)}` :
      O ? `it buys at the open on ${longDay(O.for)}` : "it starts with the first weekly review") +
    statTile("Worst fall so far", S?.since ? pct(S.worst_fall_pct, 1) : "–", `in the tests it once fell ${fmt(Math.abs(B.worst_fall_pct), 0)}%; expect that to happen again`) +
    statTile("Holds", plural(H.length, "stock"), S ? `${share(S.cash_pct)} in cash${S.trades ? ` · ${plural(S.trades, "trade")} finished, ${share(S.won_pct)} made money` : ""}` : "") +
    statTile("Next review", dayOf(pf.next_review, { weekday: "short", day: "numeric", month: "short" }), "after that day's close; trades follow at the next open");
  // trades of the last review
  const amount = Number($("pf-amount").value) || 0, room = amount / R.names;
  const shares = (sym, price) => (!amount || !num(price) ? "" : Math.floor(room / price));
  $("pf-orders-title").textContent = due ? `Trades at the open on ${longDay(O.for)}` : O ? `Last trades, at the open on ${longDay(O.for)}` : "Trades at the next open";
  $("pf-orders-sub").innerHTML = `The rule: once a week, after the last close, sell what ranks under ${R.sell_under} and refill to ${R.names} stocks from the top of the ranking, equal money in each, at most ${R.per_industry} from one industry. That limit is why it also buys some stocks ranked just below the buy list. ` +
    (O ? `Decided on the close of ${dayOf(O.as_of)} (prices from ${esc(O.source || "our feed")}) and written down ${when(O.made_at)} ${MK.tz_label}, before the trades: ${plural(O.buy.length, "stock")} to buy, ${O.sell.length} to sell.` : "The first review comes with the next refresh.") +
    ` <span class="muted">Paper money: no real orders are placed.</span>`;
  const line = (x, what) => { const r = rowOf(x.symbol) || {}, n = what === "Buy" ? shares(x.symbol, r.price) : ""; return `${openRow(x)}<td class="l">${dotTag([what === "Buy" ? "good" : "crit", what])}</td>${stockCell({ ...x, name: r.name })}<td>${rankNo(x.rank)}</td>
    <td class="l wrap">${groupOf(x)}</td><td>${fmt(r.price)}</td><td>${what === "Buy" ? share(100 / R.names) : "all of it"}</td><td>${n === "" ? "–" : n ? `<b>${fmt(n, 0)}</b> ${small(money(n * r.price))}` : `<span class="muted">one costs more than ${money(room)}</span>`}</td>
    <td class="l">${pending.has(x.symbol) ? "at the open" : x.filled || what === "Sell" ? "done" : "not filled"}</td></tr>`; };
  $("tbl-pf-orders").innerHTML = O && (O.buy.length || O.sell.length) ? `<thead><tr><th class="l">Do</th><th class="l">Stock</th><th>Rank</th><th class="l">Industry</th><th>Last price</th><th>Part of the money</th><th>${amount ? `Shares for ${money(amount)}` : "Shares"}</th><th class="l">State</th></tr></thead><tbody>` +
    O.sell.map((x) => line(x, "Sell")).join("") + O.buy.map((x) => line(x, "Buy")).join("") + "</tbody>" : emptyRow(O ? "Nothing to trade: everything it holds still ranks high enough." : "No review yet.");
  const spent = amount && O ? O.buy.reduce((a, x) => { const r = rowOf(x.symbol); return a + (r?.price ? Math.floor(room / r.price) * r.price : 0); }, 0) : 0;
  $("pf-amount-note").textContent = amount && O?.buy.length ? `${money(room)} a stock. Whole shares of this week's purchases come to ${money(spent)}.${amount < 200000 && MK.id === "IN" ? " With a small amount, brokers' fixed charges take a bigger bite than the 0.25% counted here." : ""}` : "Stays in your browser: it is not sent, saved or published.";
  $("pf-passed").innerHTML = O?.passed_over?.length ? `<b>Ranked high enough but passed over:</b> ${O.passed_over.slice(0, 8).map((x) => `${esc(x.symbol)} (${rankNo(x.rank)}): ${why0(x.why)}`).join(" · ")}` : "";
  $("pf-held").hidden = !H.length;
  $("pf-held-sub").textContent = `A stock is kept however it moves until a weekly review finds it under rank ${R.sell_under}. Losing positions are part of it: in the tests ${fmt(100 - B.profitable_pct, 0)}% of the trades lost money, ${fmt(Math.abs(B.avg_loss_pct), 0)}% on average, against ${fmt(B.avg_win_pct, 0)}% gained on the winners.`;
  $("tbl-pf").innerHTML = `<thead><tr><th class="l">Stock</th><th class="l">Industry</th><th class="l">Bought</th><th>At</th><th>Now</th><th>Return</th><th>Rank now</th><th>Weight</th><th class="l">Plan</th></tr></thead><tbody>` +
    H.map((h) => `${openRow(h)}${stockCell(h)}<td class="l wrap">${groupOf(h)}</td><td class="l">${dayOf(h.entry_date)}</td><td>${fmt(h.entry)}</td><td>${fmt(h.price)}</td><td class="${cls(h.return_pct)}"><b>${pct(h.return_pct, 1)}</b></td>
      <td>${rankNo(h.rank)}</td><td>${share(h.weight_pct, 1)}</td><td class="l wrap">${esc(h.plan)}</td></tr>`).join("") + "</tbody>";
  $("tbl-pf-trades").innerHTML = (pf.trades || []).length ? `<thead><tr><th class="l">Stock</th><th class="l">Bought</th><th class="l">Sold</th><th>Sessions</th><th>Return</th></tr></thead><tbody>` +
    pf.trades.map((t) => `${openRow(t)}<td class="l"><b>${esc(t.symbol)}</b></td><td class="l">${dayOf(t.entry_date)}</td><td class="l">${dayOf(t.exit_date)}${t.rank != null ? small(`rank ${rankNo(t.rank)}`) : ""}</td><td>${fmt(t.sessions, 0)}</td><td class="${cls(t.return_pct)}">${pct(t.return_pct, 1)}</td></tr>`).join("") + "</tbody>"
    : emptyRow("Nothing has been sold yet.");
  if (B.curve) renderTested(T, B);
}
function renderTested(T, B) {
  const n5 = B.others["Nifty 500"], X = T.tax?.["2016-26"], late = T.certainty?.["2024-26"]?.nifty_500 || {}, per = B.periods?.book || {}, per5 = B.periods?.["Nifty 500"] || {}, y25 = B.years.find((y) => y.year === 2025), G = B.largest_only || {};
  const three = (o) => ["2016-19", "2020-23", "2024-26"].map((k) => fmt(o[k]?.a_year_pct, 0)).join(", ");
  $("pf-test-sub").innerHTML = `${fmt(T.companies, 0)} companies from NSE's own files, those that later collapsed or were delisted included, after ${fmt(T.cost_pct ?? 0.25, 2)}% costs a round trip: <b>${fmt(B.a_year_pct, 1)}% a year against ${fmt(n5.a_year_pct, 1)}% for the Nifty 500</b> with dividends. ` +
    `<b>Expect less than that.</b> Much of it came from 2020–23, when small and mid caps soared: in 2016–19, 2020–23 and 2024–26 the rule made ${three(per)}% a year and the index ${three(per5)}%. ` +
    `It once fell ${fmt(Math.abs(B.worst_fall_pct), 0)}%, and in 2025 it lost ${fmt(Math.abs(y25?.book), 1)}% while the index gained ${fmt(y25?.["Nifty 500"], 1)}%. ` +
    `In 2024–26, the years kept aside to confirm it, it stayed ahead, but over so short a time that could still be luck (t ${fmt(late.t, 1)}; 2 or more would be convincing). ` +
    `Limited to the 100 most traded companies, the big banks, Reliance and TCS among them, it made ${three(G)}%: about what the index made.` +
    (X ? ` <b>All of this is before tax.</b> India takes 20% of the gain on shares sold within a year, as most of these are, and 12.5% on later sales. After tax the rule kept ${fmt(X.after, 1)}% a year, an index fund held to the end ${fmt(X.nifty_500_after, 1)}%.` : "");
  if (!pfChart) {
    const c = LC.createChart($("chart-pf"), { autoSize: true, layout: { background: { type: "solid", color: C.surface }, textColor: C.text }, grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } },
      rightPriceScale: { borderColor: C.axis, mode: LC.PriceScaleMode.Logarithmic }, timeScale: { borderColor: C.axis }, crosshair: { mode: LC.CrosshairMode.Magnet }, localization: { priceFormatter: (v) => fmt(v, 0) } });
    pfChart = { chart: c, lines: CURVES.map(([k, color]) => [k, c.addLineSeries({ color, lineWidth: 2, priceLineVisible: false, lastValueVisible: true })]) };
    c.subscribeCrosshairMove((p) => { const v = pfChart.lines.map(([k, s]) => [k, p.seriesData?.get(s)?.value]);
      $("ro-pf").textContent = p.time && v[0][1] != null ? `${dayOf(p.time, { month: "short", year: "numeric" })}: ${v.map(([k, x]) => `${k === "book" ? "rule" : k} ${fmt(x, 0)}`).join(" · ")}` : "100 at the end of 2015, log scale"; });
  }
  $("ro-pf").textContent = "100 at the end of 2015, log scale";
  for (const [k, s] of pfChart.lines) s.setData([{ time: "2015-12-31", value: 100 }, ...B.curve.dates.map((d, i) => ({ time: d, value: B.curve[k][i] })).filter((x) => x.value != null)]);
  fitOnce(pfChart, $("chart-pf"));
  const cell = (x) => `<td class="${cls(x)}">${pct(x, 1)}</td>`;
  $("tbl-pf-years").innerHTML = `<thead><tr><th class="l">Year</th><th>This rule</th><th>Nifty 500</th><th>Nifty 50</th><th>Average stock</th></tr></thead><tbody>` +
    B.years.slice().reverse().map((y) => `<tr><td class="l">${y.year}</td><td class="${cls(y.book)}"><b>${pct(y.book, 1)}</b></td>${cell(y["Nifty 500"])}${cell(y["Nifty 50"])}${cell(y["average stock"])}</tr>`).join("") + "</tbody>";
  const F = T.how_many || [], one = F[0] || {}, two = F[1] || {};
  $("pf-few-sub").textContent = `What came of holding a few stocks from the buy list, picked at random, for three months. The average gain is the same about ${fmt(one["average %"], 0)}% however many you hold. What changes is how much is left to luck: with one or two stocks, beating the index was close to a coin toss (${fmt(one["beat the Nifty 500 %"], 0)}% and ${fmt(two["beat the Nifty 500 %"], 0)}%).`;
  $("tbl-pf-few").innerHTML = `<thead><tr><th class="l">Stocks held</th><th>Made money</th><th>Beat the Nifty 500</th><th>Lost over 10%</th><th>1 time in 100, lost</th></tr></thead><tbody>` +
    F.map((x) => `<tr><td class="l"><b>${fmt(x["stocks held"], 0)}</b></td><td>${share(x["made money %"])}</td><td>${share(x["beat the Nifty 500 %"])}</td><td>${share(x["lost over 10% in"])}</td><td>${fmt(Math.abs(x["worst hundredth: at best %"]), 0)}% or more</td></tr>`).join("") + "</tbody>";
}
$("pf-amount").addEventListener("input", () => renderPortfolio());

/* ---------------- Swing trades: dips in strong stocks ---------------- */
function renderSwing(s) {
  if (!s?.rated) return;
  const R = s.rules || {}, rows = s.setups || [], T = s.tested || {}, W = s.waiting || {}, P = T.by_period || {};
  $("swing-sub").innerHTML = `Stocks that rank above ${R.min_rank} and have just had a few sharp down days (RSI(2) under ${R.max_rsi2}). The rule: buy at the next open, sell at the first close above the ${R.average}-day average, after ${R.hold_sessions} sessions at the latest. ` +
    `${rows.length ? `${plural(rows.length, "stock")} of ${fmt(s.considered, 0)} qualify` : `None of the ${fmt(s.considered, 0)} stocks ranked that high is in a dip`} on the close of ${dayOf(s.as_of)}. <span class="muted">Model output, not investment advice.</span>`;
  $("tbl-swing").innerHTML = rows.length ? `<thead><tr><th class="l">Stock</th><th>Rank</th><th class="l">Label</th><th>Price</th><th>Last 5 sessions</th><th>Sell on a close above</th><th>To get there</th><th>RSI(2)</th><th>Past year</th><th class="l">Results</th></tr></thead><tbody>` +
    rows.map((x) => `${openRow(x)}${stockCell(x, x.segment ? ` <span class="muted small">${SEG_LABEL[x.segment]}</span>` : "")}<td><b>${rankNo(x.score)}</b></td><td class="l">${sigTag(x.signal)}${x.gate_note ? small(why0(x.gate_note)) : ""}${cautionTags(x)}</td>
      <td>${fmt(x.price)}</td><td class="${cls(x.ret_5)}">${pct(100 * x.ret_5, 1)}</td><td><b>${fmt(x.exit_above)}</b></td><td>${pct(x.to_exit_pct, 1)}</td><td>${fmt(x.rsi2, 0)}</td><td class="${cls(x.year_pct)}">${pct(x.year_pct, 0)}</td><td class="l">${results(x, R.hold_sessions)}</td></tr>`).join("") + "</tbody>"
    : emptyRow("Nothing qualifies today. That is normal: dips come in clusters, when the whole market falls.");
  $("swing-method").innerHTML = `<p><b>It wins often and earns little.</b> In ${fmt(T.trades, 0)} such trades from 2016 to 2026, ${share(T.won_pct)} made money, but the average was only ${pct(T.avg_net_pct, 2)} after costs: gains of ${fmt(T.avg_win_pct, 1)}% against losses of ${fmt(Math.abs(T.avg_loss_pct), 1)}%. ` +
    `By period: ${Object.entries(P).map(([k, v]) => `${k.replace("-", "–")} ${pct(v, 2)}`).join(", ")}. Use it to time a purchase you want to make anyway, not as a way to earn a living from swings.</p>` +
    `<p><b>Waiting for a dip usually costs money.</b> For the best-ranked stocks, an order one typical day's range below the price was filled ${fmt(W.filled_pct, 0)}% of the time and earned ${pct(W.limit_avg_pct, 2)} a signal over the following month; buying at the next open earned ${pct(W.open_avg_pct, 2)}. The stocks that never dipped went on to gain ${fmt(W.missed_avg_pct, 1)}%.</p>` +
    `<p><b>What was here before did not work.</b> The first version of this tab fitted a buy and a sell level to each stock's own past year and listed the stocks where that had worked, with 58–59% of past trades won. On years it had not seen, only 31–37% of those trades won and they did worse than the average stock. Levels fitted to the past look good on the past.</p>`;
}

/* ---------------- Costs ---------------- */
const usd = (x, d = 2) => (x == null ? "–" : `$${Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })}`);
function renderCosts(c) {
  if (!c) return;
  const T = c.totals, B = c.budget, fx = c.usd_inr;
  const inr = (x) => (fx && x != null ? ` · ₹${Number(x * fx).toLocaleString("en-IN", { maximumFractionDigits: 0 })}` : "");
  const pctOf = (x, cap) => (cap > 0 ? `${fmt(100 * x / cap, 0)}% of the ${usd(cap)} budget` : "no budget cap");
  const t = (label, value, meta = "") => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
  $("cost-tiles").innerHTML =
    t("Spent this month", usd(T.month_to_date_usd), `${esc(c.month)}${inr(T.month_to_date_usd)}`) +
    t("Projected for the month", usd(T.projected_month_usd), `at the last 7 days' rate${inr(T.projected_month_usd)}`) +
    t("AI spend today", usd(T.today_llm_usd, 3), pctOf(T.today_llm_usd, B.daily_usd) + " a day") +
    t("AI spend this month", usd(T.llm_month_to_date_usd), pctOf(T.llm_month_to_date_usd, B.monthly_usd) +
      (c.blocked ? `<br><span class="down">Paused: ${esc(c.blocked)}</span>` : ""));
  const L = c.llm, gh = c.platform.github_actions, rows = [];
  const names = { xai: "xAI Grok API", anthropic: "Anthropic Claude API" };
  for (const k of ["xai", "anthropic"]) {
    const g = L.by_provider.find((x) => x.key === k), off = (L.outages || []).find((x) => x.provider === k);
    const use = g ? `${fmt(g.calls, 0)} calls${g.failed ? ` (${g.failed} failed)` : ""} · ${fmt(g.input_tokens / 1e3, 0)}k in / ${fmt(g.output_tokens / 1e3, 0)}k out tokens · ${fmt(g.searches, 0)} searches`
      : (L.keys[k] ? "No calls yet this month" : "Not configured");
    rows.push([names[k], use, g ? usd(g.cost_usd, 3) : usd(0), off ? `<span class="down">Off since ${esc(off.since.slice(0, 10))}: ${esc(off.reason)}</span>` : L.keys[k] ? "Pay per use" : "Off"]);
  }
  rows.push(["GitHub Actions", gh ? (gh.error ? `Usage not available: ${esc(gh.error)}` : `${fmt(gh.runs, 0)} runs · ${fmt(gh.minutes, 0)} minutes`) : "Runs the refreshes (usage appears after the next scheduled run)",
    usd(gh?.cost_usd || 0), gh?.note || "Free for public repositories"]);
  for (const f of c.platform.fixed) rows.push([esc(f.name), "Fixed monthly cost (from COST_FIXED_MONTHLY)", usd(f.monthly_usd * (c.platform.fixed_month_to_date_usd / Math.max(c.platform.fixed.reduce((a, x) => a + x.monthly_usd, 0), 1e-9))), `${usd(f.monthly_usd)} a month`]);
  for (const f of c.free) rows.push([esc(f.name), esc(f.use), usd(0), esc(f.note)]);
  $("tbl-cost-svc").innerHTML = `<thead><tr><th class="l">Service</th><th class="l">Usage this month</th><th>Cost</th><th class="l">Pricing</th></tr></thead><tbody>` +
    rows.map((r) => `<tr><td class="l"><b>${r[0]}</b></td><td class="l wrap">${r[1]}</td><td>${r[2]}</td><td class="l wrap muted">${r[3]}</td></tr>`).join("") +
    `<tr><td class="l"><b>Total</b></td><td class="l"></td><td><b>${usd(T.month_to_date_usd)}</b></td><td class="l muted">${fx ? `≈ ₹${Number(T.month_to_date_usd * fx).toLocaleString("en-IN", { maximumFractionDigits: 0 })} at ₹${fmt(fx, 2)}/$` : ""}</td></tr></tbody>`;
  $("tbl-cost-purpose").innerHTML = !L.by_purpose.length ? '<tbody><tr><td class="empty">No AI calls this month.</td></tr></tbody>' :
    `<thead><tr><th class="l">Task</th><th>Calls</th><th>Searches</th><th>Tokens in / out</th><th>Cost</th></tr></thead><tbody>` +
    L.by_purpose.map((g) => `<tr><td class="l">${esc(g.key)}</td><td>${fmt(g.calls, 0)}</td><td>${fmt(g.searches, 0)}</td>
      <td>${fmt(g.input_tokens / 1e3, 0)}k / ${fmt(g.output_tokens / 1e3, 0)}k</td><td>${usd(g.cost_usd, 3)}</td></tr>`).join("") + "</tbody>";
  const mx = Math.max(...L.per_day.map((d) => d.cost_usd), 1e-9);
  $("tbl-cost-day").innerHTML = `<thead><tr><th class="l">Day</th><th class="l">Cost</th></tr></thead><tbody>` +
    L.per_day.slice().reverse().map((d) => `<tr><td class="l">${esc(d.date)}</td><td class="l">${usd(d.cost_usd, 3)}<span class="cost-bar" style="width:${Math.round(160 * d.cost_usd / mx)}px"></span></td></tr>`).join("") + "</tbody>";
  const P = L.prices, basis = Object.entries(L.cost_basis || {}).map(([k, v]) => `${v} ${k}`).join(", ");
  $("cost-method").innerHTML = `<p>Every AI call is priced when it is made and logged. Where xAI reports a call's cost, that figure is used; otherwise the cost is estimated from list prices${basis ? ` (this month: ${esc(basis)})` : ""}. ` +
    `Estimates use xAI ${usd(P.xai.input_per_m)} / ${usd(P.xai.output_per_m)} per million input / output tokens and ${usd(P.xai.search_per_k)} per 1,000 searches; ` +
    `Claude ${usd(P.anthropic.input_per_m)} / ${usd(P.anthropic.output_per_m)} and ${usd(P.anthropic.search_per_k)} per 1,000 searches. The xAI defaults are set high so spend is not understated; set your own in the XAI_PRICE_* settings. Your provider's console shows the billed amount.</p>` +
    `<p>Spend caps: ${B.daily_usd > 0 ? `AI calls stop for the day at ${usd(B.daily_usd)}` : "no daily cap"}, ${B.monthly_usd > 0 ? `for the month at ${usd(B.monthly_usd)}` : "no monthly cap"}, and at most ${fmt(B.max_calls_per_hour, 0)} calls an hour (LLM_DAILY_BUDGET_USD, LLM_MONTHLY_BUDGET_USD, LLM_MAX_CALLS_PER_HOUR). The app keeps working without them: news falls back to its word lists and fair values to their base estimate.</p>` +
    `<p>The projection adds the last 7 days' AI rate for the rest of the month to what's spent, plus fixed costs. Totals are in US dollars${fx ? `; rupee figures use today's USD/INR of ${fmt(fx, 2)}` : ""}.</p>`;
}

/* ---------------- AI provider off ---------------- */
/* What isn't working, above everything else: a page that goes quiet must say so. */
function renderNotice(st) {
  const out = [], o = (st.llm?.outages || [])[0];
  if (STATIC && stopped(st)) out.push(`<b>Nothing has been refreshed since ${when(st.updated_at)} ${esc(MK.tz_label)}.</b> The 10-minute refresh seems to have stopped: prices, ranks and signals below are from then.`);
  if (st.ranking?.stale) out.push(`<b>The ranking is from the close of ${dayOf(st.ranking.as_of)}:</b> newer prices could not be read. Until they can be, there are no new picks.`);
  if (o) {
    const where = { xai: "console.x.ai", anthropic: "console.anthropic.com" }[o.provider] || "the provider's console";
    const fix = o.status === 402 ? `Add credit at ${where} to turn it back on.` : o.status === 401 ? `Create a new key at ${where} and update the app's secret.` : `Check the account at ${where}.`;
    out.push(`<b>${esc(o.name)} is off since ${esc(new Date(o.since).toLocaleDateString(MK.locale, { day: "numeric", month: "short" }))}: ${esc(o.reason)}.</b> ` +
      `Until it is back, news is scored by simple word rules and nothing checks fair values against the news. ${esc(fix)}`);
  }
  $("notice").hidden = !out.length;
  $("notice").innerHTML = out.map((t) => `<div>${dot("warn")}${t}</div>`).join("");
}
/* The published page is refreshed every 10 minutes in market hours. An hour without one means the job has stopped. */
function stopped(st, now = Date.now()) {
  const t = new Date(shift(now / 1000) * 1000), day = t.getUTCDay(), hm = t.toISOString().slice(11, 16); // the exchange's own clock
  return !!st.updated_at && day > 0 && day < 6 && hm >= MK.open_time && hm < MK.close_time && now - new Date(st.updated_at) > 3600e3;
}

/* ---------------- Follow-up: every signal, and a stock you own ---------------- */
const ACT = { exit: ["crit", "Sell"], watch: ["warn", "Don't add"], hold: ["good", "Keep"], closed: ["off", "Closed"] };
const part = (x) => (x == null ? '<span class="muted">–</span>' : `<span class="${cls(x)}">${pct(x, 1)}</span>`);
const recordText = (r) => `${r.closed} closed, ${pp(r.win_rate)} made money, ${pct(100 * r.avg_return, 1)} on average` +
  (r.avg_excess_vs_index != null ? ` (${pct(100 * r.avg_excess_vs_index, 1)} against the ${MK.index_name})` : "");
function renderFollowup(f) {
  if (!f) return;
  const rows = f.signals || [], n = (a) => rows.filter((x) => x.action === a).length, r = f.record || {}, o = f.old_record || {};
  $("fu-sub").innerHTML = `${rows.length - n("closed")} open: ${n("exit")} to sell, ${n("watch")} not to add to, ${n("hold")} to keep. ` +
    (r.closed ? `Signals of the ranking so far: ${esc(recordText(r))}. ` : "") +
    (o.closed ? `Signals from before the ranking, with a target and a stop: ${esc(recordText(o))}. ` : "") +
    `Each move is split into what the market did, what the stock's industry did beyond that, and what the stock did on its own. ` + (onPhone ? "You get a phone alert when it is time to sell." : "When it is time to sell, it says so here and under Alerts. Phone alerts are off; the Alerts tab says how to turn them on.");
  $("tbl-followup").innerHTML = !rows.length ? emptyRow("No signals in the last few weeks.") :
    `<thead><tr><th class="l">Stock</th><th class="l wide">Do</th><th class="l">Why, and what has happened since</th><th>Signal at</th><th>Now or sold at</th><th>Move</th><th>Market</th><th>Industry</th><th>Stock itself</th></tr></thead><tbody>` +
    rows.map((x) => `${openRow(x)}<td class="l"><b>${esc(x.symbol)}</b>${small(`${esc(String(x.signal).replace(/ candidate$/, ""))}${x.ranked ? "" : " (old rule)"}, ${dayOf(x.entry_date)}`)}<span class="narrow">${dotTag(ACT[x.action])}</span></td>
      <td class="l wide">${dotTag(ACT[x.action])}</td><td class="l wrap advice">${esc(x.text)}${events(x.events, 3)}</td>
      <td>${fmt(x.entry)}</td><td>${fmt(x.status === "open" ? x.price : x.exit)}</td><td><b>${part(x.return_pct)}</b></td><td>${part(x.market_pct)}</td>
      <td title="${esc(x.group || "")}">${part(x.group_pct)}</td><td>${part(x.own_pct)}</td></tr>`).join("") + "</tbody>";
}
let closesOf = {};
async function closesFor(id) { return closesOf[id] ||= await api(`/api/closes?market=${id}`); }
/* Splits the move of a purchase: nothing typed here is sent anywhere. */
function splitMove(d, sym, day, paid) {
  const c = d.closes[sym];
  if (!c) return { error: `${sym} is not among the stocks we follow in this market.` };
  let i = d.dates.length - 1;
  while (i >= 0 && d.dates[i] > day) i--;
  if (i < 0) return { error: `Our price file starts on ${d.dates[0]}. Pick a later date.` };
  while (i < d.dates.length && c[i] == null) i++;
  let j = d.dates.length - 1;
  while (j > i && c[j] == null) j--;
  if (i >= d.dates.length) return { error: `No prices for ${sym} after ${day}.` };
  const mv = (a, p = i, q = j) => (a[p] && a[q] ? a[q] / a[p] - 1 : null), price = paid || c[i];
  const others = Object.keys(d.closes).filter((s) => s !== sym && d.groups[s] && d.groups[s] === d.groups[sym]);
  const peers = (p, q) => { const xs = others.map((s) => mv(d.closes[s], p, q)).filter((x) => x != null); return { n: xs.length, avg: xs.length >= 4 ? xs.reduce((a, b) => a + b, 0) / xs.length : null }; };
  const total = c[j] / price - 1, market = mv(d.index), g = peers(i, j), group = g.avg == null || market == null ? null : g.avg - market;
  // the sessions that did most of it, each next to the market and to its own kind
  const days = [];
  for (let p = i, q = i + 1; q <= j; q++) {
    if (c[q] == null) continue;
    const r = mv(c, p, q);
    if (Math.sign(r) === Math.sign(c[j] / c[i] - 1) && Math.abs(r) >= 0.01) days.push({ day: d.dates[q], r, market: mv(d.index, p, q), group: peers(p, q).avg });
    p = q;
  }
  return { sym, from: d.dates[i], to: d.dates[j], price, last: c[j], total, market, group, groupName: d.groups[sym], peers: g.n, own: market == null ? null : total - market - (group || 0),
           days: days.sort((a, b) => Math.abs(b.r) - Math.abs(a.r)).slice(0, 3) };
}
const lower = (name) => (/^[A-Z][a-z]/.test(name) ? name[0].toLowerCase() + name.slice(1) : name); // but not "IT Services"
const stories = (d, refs) => (refs || []).map((k) => d.stories[k]);
const reportedOn = (d, sym, x) => stories(d, d.on_days?.[sym]?.[x.day]);
function daysTable(d, m) {
  if (!m.days.length) return "";
  const share = (v) => `<td>${v == null ? "–" : `<span class="${cls(v)}">${pct(100 * v, 1)}</span>`}</td>`;
  return `<h3 class="mt">The days that did most of it, and what was reported</h3><table class="parts days"><thead><tr><th class="l">Day</th><th>${esc(m.sym)}</th><th>${esc(MK.index_name)}</th>` +
    `<th>${m.groupName ? `Other ${esc(lower(m.groupName))}` : "Its industry"}</th></tr></thead><tbody>` +
    m.days.map((x) => {
      const own = reportedOn(d, m.sym, x), all = d.market_days?.[x.day];
      const said = [...own, ...(all && Math.abs(x.market || 0) >= 0.005 && Math.sign(x.market) === Math.sign(x.r) ? [all] : [])];
      return `<tr class="day"><td class="l">${dayOf(x.day)}</td>${share(x.r)}${share(x.market)}${share(x.group)}</tr>` +
        `<tr class="why"><td class="l" colspan="4">${said.length ? events(said, 3) : `<span class="muted">${d.on_days?.[m.sym]?.[x.day] ? "We searched the news of that day and found no reason." : d.news_from && x.day < d.news_from ? `Our stored headlines start on ${dayOf(d.news_from)}.` : "We saw no headline or filing that gives a reason."}</span>`}</td></tr>`;
    }).join("") + "</tbody></table>";
}
/* What the tested rule does with a stock that stands here. */
function ruleText(r) {
  const line = pf?.rule?.sell_under || 70, bad = screen?.labels?.all?.Avoid?.["63"]?.excess_pct ?? -1.8;
  if (r.signal === "Buy list") return "Keep it. It would still be bought today.";
  if (r.signal === "Wait") return `Keep it, but don't add: it ${r.gate_note || "has something against it"}.`.replace("it the market", "the market");
  if (r.signal === "Hold") return `Keep it, but don't add. It is sold once a weekly review finds it under rank ${line}.`;
  if (r.signal === "Avoid") return `Sell it at the next weekly review. The rule sells anything under rank ${line}, and the bottom 30% is the group that lagged most reliably (${pct(bad, 1)} against the average stock over three months).`;
  return `It would not hold this: at its weekly review it sells anything under rank ${line} and moves the money to the top of the list. That is a small difference in odds, not a forecast that the price will fall.`;
}
function ownText(m, row, sig) {
  const w = (x) => pct(100 * x, 1), out = [];
  const parts = [["the market", m.market], [m.groupName ? `its industry, ${lower(m.groupName)}` : "its industry", m.group], ["the stock itself", m.own]].filter(([, v]) => v != null);
  const same = parts.filter(([, v]) => Math.sign(v) === Math.sign(m.total)).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  out.push(`${esc(m.sym)} is ${m.total < 0 ? "down" : "up"} ${fmt(Math.abs(100 * m.total), 1)}% since ${dayOf(m.from)}.` +
    (same.length && Math.abs(m.total) > 0.004 ? ` The biggest part is ${esc(same[0][0])} (${w(same[0][1])})${same[1] && Math.abs(same[1][1]) > 0.004 ? `, then ${esc(same[1][0])} (${w(same[1][1])})` : ""}.` : ""));
  if (sig) out.push(`<b>Our signal of ${dayOf(sig.entry_date)}:</b> ${esc(sig.text)}`);
  if (!row) return out;
  if (row.win_21 != null) {
    out.push(`<b>Where it stands:</b> rank ${rankNo(row.score)} of 100, ${sigTag(row.signal)} (momentum ${rankNo(row.score_momentum)}, steadiness ${rankNo(row.score_steady)}).`);
    out.push(`<b>What the tested rule would do:</b> ${esc(ruleText(row))}`);
    out.push(`<b>The odds from here:</b> of the stocks that stood here, ${share(row.win_21)} made money over the next month and ${share(row.win_63)} over three, after costs. In three months it will most likely be between ${range(row.low_63, row.high_63)} (8 cases in 10). ` +
      `What you paid doesn't change these odds, so getting back to your price is not a reason to hold.`);
    if (row.giant) out.push(`It is one of the 100 most traded companies. ` + (row.signal === "Avoid" ? "Among those too the bottom of the list lagged in our tests, though its top did no better than the average stock."
      : "Among those a high rank earned no more than the average stock in our tests, so take its place on the list lightly."));
  } else out.push(`<b>Our view:</b> none. ${screen?.rated ? "It has too short a price history to be ranked." : "No ranking we tested worked on US stocks."}${row.low_63 ? ` In three months it will most likely be between ${range(row.low_63, row.high_63)} (8 cases in 10).` : ""}`);
  for (const c of row.cautions || []) out.push(`<b>Look twice:</b> ${esc(c.text)}.`);
  return out;
}
let followup = null;
$("own-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const sym = $("own-sym").value.trim().toUpperCase().replace(/\.(NS|BO)$/, ""), bought = $("own-date").value, paid = Number($("own-price").value) || null, id = MK.id;
  $("own-out").innerHTML = '<span class="muted">Checking…</span>';
  try {
    const d = await closesFor(id), m = splitMove(d, sym, bought, paid);
    if (id !== MK.id) return;
    if (m.error) { $("own-out").innerHTML = `<p class="muted">${esc(m.error)}</p>`; return; }
    const sig = (followup?.signals || []).filter((x) => x.symbol === sym && x.action !== "closed").pop();
    const line = (n, v, note = "") => `<tr><td class="l">${n}${note ? ` <span class="muted">${note}</span>` : ""}</td><td>${v == null ? "–" : `<span class="${cls(v)}">${pct(100 * v, 1)}</span>`}</td></tr>`;
    const told = new Set(m.days.flatMap((x) => reportedOn(d, sym, x)));
    const news = events(stories(d, d.events?.[sym]).filter((x) => x.when.slice(0, 10) >= m.from && !told.has(x)), 4);
    const [why, ...next] = ownText(m, rowOf(sym), sig).map((t) => `<p class="verdict">${t}</p>`);
    $("own-out").innerHTML = why +
      `<table class="parts"><tbody>${line("Market", m.market, esc(MK.index_name))}${line("Industry beyond the market", m.group, m.group == null ? "too few of its peers followed" : `${esc(m.groupName)}, ${m.peers} others`)}` +
      `${line("The stock itself", m.own, "including the difference between your price and that day's close")}${line(`Your purchase at ${fmt(m.price)}, now ${fmt(m.last)}`, m.total)}</tbody></table>` + daysTable(d, m) + (next.length ? `<h3 class="mt">What now</h3>${next.join("")}` : "") +
      (news ? `<h3 class="mt">${told.size ? "Other news" : "News"} and filings since then</h3>${news}` : "");
  } catch (err) { $("own-out").innerHTML = `<p class="muted">Prices could not be loaded: ${esc(err.message)}</p>`; }
});

/* ---------------- Other forecasts ---------------- */
const SRC_ORDER = ["ours", "options", "kalshi", "random_walk"];
function cmpCell(v, spot) {
  if (!v) return '<td class="cmp"><span class="muted">–</span></td>';
  const pu = v.p_up == null ? "" : `<br><span class="muted">P(up) ${pp(v.p_up)}</span>`;
  return `<td class="cmp" title="${esc(v.note || "")}"><b>${fmt(v.q50)}</b> <span class="muted">${pct(100 * (v.q50 / spot - 1), 2)}</span>` +
    `<br><span class="muted">${fmt(v.q05)}–${fmt(v.q95)}</span>${pu}</td>`;
}
function renderCompare(b) {
  const live = b?.live, names = b?.sources || {};
  const srcs = SRC_ORDER.filter((s) => (live?.indices || []).some((ix) => (ix.targets || []).some((t) => t.sources[s])));
  if (!live || !srcs.length) { $("tbl-cmp").innerHTML = '<tbody><tr><td class="empty">Comparison appears after the first refresh.</td></tr></tbody>'; }
  else {
    $("tbl-cmp").innerHTML = `<thead><tr><th class="l">Index</th><th class="l">Close of</th><th>Level</th>` +
      srcs.map((s, i) => `<th class="${i === 1 ? "sep" : ""}">${esc(names[s] || s)}</th>`).join("") + "</tr></thead><tbody>" +
      live.indices.map((ix) => ix.error ? `<tr><td class="l"><b>${esc(ix.name)}</b></td><td class="l muted" colspan="${2 + srcs.length}">${esc(ix.error)}</td></tr>` :
        ix.targets.map((t, j) => `<tr><td class="l">${j ? "" : `<b>${esc(ix.name)}</b>`}</td>
          <td class="l">${esc(new Date(t.target + "T12:00:00Z").toLocaleDateString(MK.locale, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }))}
          <br><span class="muted" style="font-size:11px">${fmt(t.sessions, 1)} sessions</span></td><td>${j ? "" : fmt(ix.spot)}</td>` +
          srcs.map((s, i) => cmpCell(t.sources[s], ix.spot).replace('<td class="cmp"', `<td class="cmp${i === 1 ? " sep" : ""}"`)).join("") + "</tr>").join("")).join("") + "</tbody>";
    const notes = [...new Set(live.indices.flatMap((ix) => (ix.targets || []).flatMap((t) => Object.entries(t.sources)
      .filter(([s]) => s === "options").map(([, v]) => `${ix.name}: ${v.note}`))))];
    $("cmp-sub").textContent = "Our forecast next to the market's own: the range the options market prices, the Kalshi crowd's odds (S&P 500 and Nasdaq-100, next close), and a random walk that knows nothing. " +
      "Each cell shows the median, the 90% range and, where the source takes a view, P(up). Option ranges are risk-neutral, so they usually run a little wide and take no view on direction. " +
      (notes.length ? `Options basis: ${notes.join("; ")}.` : "") + (live.kalshi_error ? ` Kalshi did not answer: ${live.kalshi_error}.` : "");
  }
  const sc = b?.scorecard || [];
  $("tbl-cmp-score").innerHTML = !sc.length ? '<tbody><tr><td class="empty">Scoring starts when the first forecast close is in: comparisons are on the same closes, so give it a few sessions.</td></tr></tbody>' :
    `<thead><tr><th class="l">Index</th><th class="l">Horizon</th><th class="l">Source</th><th>Forecasts</th><th>Closes</th><th>90% range held</th><th>50% range held</th><th>Quantile loss</th><th>Ours better by</th><th>P(up) Brier: source / ours</th></tr></thead><tbody>` +
    sc.map((r) => `<tr><td class="l">${esc((live?.indices || []).find((ix) => ix.symbol === r.symbol)?.name || r.symbol)}</td><td class="l">${esc(r.lead)}</td>
      <td class="l">${r.source === "ours" ? "<b>" + esc(names.ours || "Ours") + "</b>" : esc(names[r.source] || r.source)}</td><td>${fmt(r.n, 0)}</td><td>${r.closes == null ? "–" : fmt(r.closes, 0)}</td>
      <td>${pp(r.band90_coverage)}</td><td>${pp(r.band50_coverage)}</td><td>${fmt(r.pinball_pct, 3)}%</td>
      <td class="${cls(r.ours_better_by)}">${r.ours_better_by == null ? "–" : pct(100 * r.ours_better_by, 0)}</td>
      <td>${r.brier == null ? "–" : `${fmt(r.brier, 3)} / ${fmt(r.brier_ours, 3)}`}</td></tr>`).join("") + "</tbody>";
  const eq = b?.equities;
  if (eq) {
    const rk = eq.ranking || {}, rg = eq.ranges || {};
    const ic = (k, n) => rk[k] ? `${n} ${fmt(rk[k].mean_ic, 3)}${rk[k].t_stat != null ? ` (t ${fmt(rk[k].t_stat, 1)})` : ""}` : null;
    const parts = [ic("ours", "our ranking"), ic("street", "Street consensus upside"), ic("fair_value", "our fair-value upside")].filter(Boolean);
    const rng = ["ours", "options"].filter((k) => rg[k]).map((k) => `${k === "ours" ? "ours" : "options"} held ${pp(rg[k].coverage90)} at an average width of ${fmt(rg[k].avg_width_pct, 1)}%`);
    const n = eq.snapshots_scored, early = n < 30; // consecutive days share 9 of their 10 sessions
    $("cmp-eq").textContent = n ? `Stocks, 10 sessions ahead, ${plural(n, "day")} scored${early ? ` (they overlap, so this is about ${plural(Math.max(1, Math.round(n / 10)), "separate stretch", "separate stretches")}: far too little to judge)` : ""}. ` +
        `Rank correlation with the actual returns: ${parts.join("; ")}. 90% ranges: ${rng.join("; ")}.`
      : `Stocks: ${eq.snapshots_logged || 0} daily snapshot${eq.snapshots_logged === 1 ? "" : "s"} of every source's view logged${eq.first_snapshot ? ` since ${eq.first_snapshot}` : ""}; each is scored 10 sessions later (ranking against the Street's targets, ranges against the options market).`;
  }
}

/* ---------------- Screener ---------------- */
let screen = null, sortKey = "score", sortDir = -1, segSel = "";
const COLS = [ // key, title, class, only where there is a tested ranking
  ["symbol", "Stock", "l"], ["score", "Rank"], ["signal", "Label", "l", 1], ["price", "Price"], ["sector", "Sector", "l"],
  ["win_21", "Made money in the<br>tests, 1 / 3 months", "", 1], ["dn_21", "Likely range<br>in 1 month"], ["dn_63", "Likely range<br>in 3 months"],
  ["year_pct", "Past<br>year"], ["from_high_pct", "From 52-<br>week high"], ["earnings_in_sessions", "Results", "l"],
  ["score_momentum", "Momentum"], ["score_steady", "Steadiness", "", 1], ["score_value", "Value"], ["score_quality", "Quality"],
  ["fair_value", "Fair value"], ["upside_pct", "Upside"], ["pe", "P/E"],
  // other views of the same stock, to the right of ours
  ["low_10d", "Our 10-session<br>range (90%)", "sep"], ["opt_move_10d_pct", "Options 10-session<br>range (90%)"], ["street_upside_pct", "Street<br>target"], ["street_rating", "Street<br>rating", "l"],
];
/* News check of the fair value: a recent shock and what the review found. */
const VFLAG = { unexplained_shock: ["warn", "Shock: news not checked"], structural_hit: ["crit", "Structural hit"],
  possible_overreaction: ["good", "Possible overreaction"] };
const valTag = (r) => {
  const f = VFLAG[r.valuation_flag];
  if (f && !(r.cautions || []).some((c) => c.kind === "fall" || c.kind === "damage")) return `<br><span class="tag ev" title="${esc(r.valuation_note || "")}">${dot(f[0])}${f[1]}</span>`;
  return r.valuation_status === "reviewed" ? `<br><span class="muted small" title="${esc(r.valuation_note || "")}">news-checked</span>` : "";
};
function valuationHtml(r) {
  if (!r || r.fair_value_base === undefined) return "";
  const legs = [[`Peers${r.peers_basis ? `: ${esc(r.peers_basis)}` : ""}`, r.fv_peers],
    [`Analysts' target${r.n_analysts ? ` (${fmt(r.n_analysts, 0)})` : ""}, discounted from 12 months out to today; may lag news`, r.fv_street]];
  const FVC = { high: "the two views agree and many analysts follow it", medium: "the two views differ somewhat", low: "only one view, or they differ a lot",
    unreliable: "the inputs contradict each other, so no upside is shown" };
  let h = `<div class="kv">${legs.map(([n, v]) => `<div><span>${n}</span>${v == null ? "–" : fmt(v)}</div>`).join("")}
    <div><span>Base fair value (both views blended)</span>${fmt(r.fair_value_base)}</div>
    <div><span>Confidence</span>${r.fv_confidence ? `<b>${esc(r.fv_confidence)}</b>: ${FVC[r.fv_confidence] || ""}${r.fv_note ? `. ${esc(r.fv_note)}` : ""}` : "no sound basis for a value"}</div>
    <div><span>${r.valuation_status === "reviewed" ? "After the news check" : r.valuation_status === "review_needed" ? "Used until the news is checked" : "Fair value used (no shock to check)"}</span><b>${fmt(r.fair_value)}</b> ${r.valuation_adj_pct != null ? `(${pct(r.valuation_adj_pct, 1)})` : ""}</div></div>`;
  h += `<p class="muted">${screen?.rated ? "For information: fair value is not part of the rank. There is no free record of what companies' numbers looked like in the past, so it can't be tested the way the ranking was. " : ""}` +
    `Earnings, multiples and the consensus were last refreshed ${r.fundamentals_as_of ? `${when(r.fundamentals_as_of)} ${MK.tz_label}` : "at an unknown time"} (once a day). ` +
    `The news check reruns whenever material company news or a price shock comes in, and once a day for the top-ranked stocks.</p>`;
  const sh = r.shock;
  if (sh) h += `<p><b>Price shock:</b> ${sh.kind} of ${pct(sh.move_pct, 1)} since ${esc(sh.date)} while the market moved ${pct(sh.market_move_pct, 1)}; ` +
    `${pct(sh.excess_pct, 1)} beyond what its beta explains (${fmt(Math.abs(sh.z), 1)}× its usual daily surprise).</p>`;
  const v = r.review;
  if (v) {
    h += `<p><b>${esc(v.classification[0].toUpperCase() + v.classification.slice(1))}</b> · intrinsic value ${pct(v.intrinsic_value_impact_pct, 0)} · confidence ${pp(v.confidence)}` +
      `${v.horizon ? ` · ${esc(v.horizon)}` : ""}${v.analyst_target_stale ? " · consensus target predates the news" : ""}</p>` +
      `<p>${esc(v.cause)}${v.summary ? ` ${esc(v.summary)}` : ""}</p>` +
      (v.evidence?.length ? `<ul>${v.evidence.map((e) => `<li>${esc(e.claim)}${e.source ? ` <span class="muted">(${esc(e.source)}${e.date ? ", " + esc(e.date) : ""})</span>` : ""}</li>`).join("")}</ul>` : "") +
      (v.watch?.length ? `<p class="muted">Would change the view: ${v.watch.map(esc).join("; ")}</p>` : "") +
      `<p class="muted">Checked by ${esc(v.by)} at ${when(v.generated_at)} ${MK.tz_label}, price then ${fmt(v.price_at_review)}.</p>`;
  } else if (r.valuation_status === "review_needed") {
    h += `<p class="muted">${esc(r.valuation_note)}. With an LLM key set and in credit (XAI_API_KEY or ANTHROPIC_API_KEY) the cause is looked up in the news and classified as structural, temporary or noise. Until then an unexplained fall keeps the stock off the daily picks.</p>`;
  }
  return h;
}
const results = (r, near = 10) => {
  if (!r.earnings_date) return '<span class="muted">–</span>';
  const n = r.earnings_in_sessions, d = dayOf(r.earnings_date), guess = r.earnings_source === "estimate" ? ", estimate" : "";
  if (n === null || n === undefined) return `<span class="muted">${d}${guess}</span>`;
  const sub = small((n === 0 ? "next session" : `in ${plural(n, "session")}`) + guess);
  return n <= near ? `<span title="Results are close: the price can jump either way"><span class="dot warn" style="margin-right:6px"></span>${d}${sub}</span>` : `<span class="muted">${d}</span>${sub}`;
};
/* a likely range in prices, with what it means in percent */
const moveCell = (r, h) => (num(r[`low_${h}`]) === null ? "–" : `${range(r[`low_${h}`], r[`high_${h}`])}${small(`${pct(r[`dn_${h}`], 0)} to ${pct(100 * (r[`high_${h}`] / r.price - 1), 0)}`)}`);
function renderSegs() {
  const el = $("scr-seg"), segs = MK.segments || [];
  el.hidden = !segs.length || !screen;
  if (el.hidden) return;
  const n = (s) => screen.rows.filter((r) => !s || r.segment === s).length;
  el.innerHTML = [["", "All"], ...segs.map((s) => [s.segment, s.label])].map(([k, label]) =>
    `<button class="seg" data-seg="${k}" aria-pressed="${k === segSel}" title="${k ? esc(segs.find((s) => s.segment === k).index) + (segs.find((s) => s.segment === k).source === "nse" ? "" : " (" + esc(segs.find((s) => s.segment === k).source) + ")") : "Every segment"}">${esc(label)} <span class="muted">${n(k)}</span></button>`).join("");
}
$("scr-seg").addEventListener("click", (e) => { const b = e.target.closest("button[data-seg]"); if (b) { segSel = b.dataset.seg; renderScreener(); } });
/* What each label went on to do in the tests, above the list that uses them. */
function renderLabels() {
  const L = screen.labels || {}, A = L.all || {}, G = L.largest || {}, buy = A["Buy list"]?.["21"] || {};
  $("scr-legend").hidden = !screen.rated;
  if (!screen.rated) return;
  $("scr-legend-sub").innerHTML = `What such stocks went on to do from 2016 to 2026, after costs, companies that later collapsed or were delisted included. "Against the average" is the lead over the average stock in the same weeks. ` +
    `<b>The labels shift the odds a little; they don't tell you what one stock will do.</b> Since 2024 the buy list's lead has been smaller (${pct(buy.late_excess_pct, 1)} a month) and could be luck.`;
  const cell = (o) => (!o ? "<td>–</td><td>–</td>" : `<td>${share(o.up_pct)}</td><td title="t-statistic ${tnum(o.t)}"><span class="${Math.abs(o.t) >= 2 ? cls(o.excess_pct) : ""}">${pct(o.excess_pct, 1)}</span> <span class="muted small">${sure(o.t)}</span></td>`);
  $("tbl-labels").innerHTML = `<thead><tr><th class="l" rowspan="2">Label</th><th class="l wide" rowspan="2">What it means</th><th colspan="2" class="c">After 1 month</th><th colspan="2" class="c">After 3 months</th><th colspan="2" class="c">The 100 most traded companies, 3 months</th></tr>
    <tr>${"<th>Made money</th><th>Against the average</th>".repeat(3)}</tr></thead><tbody>` +
    Object.keys(LABELS).filter((k) => A[k]).map((k) => `<tr><td class="l">${sigTag(k)}<span class="narrow muted small">${esc(LABELS[k][1])}</span></td><td class="l wrap wide" style="min-width:220px">${esc(LABELS[k][1])}</td>${cell(A[k]["21"])}${cell(A[k]["63"])}${cell(G[k]?.["63"])}</tr>`).join("") + "</tbody>";
}
function renderScreener(data) {
  if (data) {
    screen = data;
    for (const r of data.rows) for (const h of [21, 63]) r[`dn_${h}`] = num(r[`low_${h}`]) === null || !r.price ? null : 100 * (r[`low_${h}`] / r.price - 1);
    $("own-syms").innerHTML = data.rows.map((r) => `<option value="${esc(r.symbol)}">${esc(r.name || "")}</option>`).join("");
    const K = data.ranking;
    $("scr-sub").innerHTML = (data.rated ? `${data.rows.length} companies (${esc(data.universe_name || "")}). <b>Rank</b> runs from 0 to 100: half momentum (how far a stock has risen over 6 to 12 months, and whether it trades above its 200-day average), half steadiness (that rise for the risk taken, nearness to its 52-week high, low volatility). ` +
        (K ? `Worked out on the close of ${longDay(K.as_of)} from ${esc(K.source)}, and again after every session. ` : "The ranking is not ready yet. ") + "Value, quality and fair value are shown for information and are not part of the rank. "
      : `${data.rows.length} ${esc(data.universe_name || "stocks")}. ${usNote()} The number under Rank is only an order to read the list in: the average of value, quality and momentum. `) +
      `The likely ranges hold 8 cases in 10. The columns on the right are other views of the same stock: the 10-session range its options price, and Wall Street's 12-month target and rating (via Yahoo). Prices in ${esc(MK.currency_symbol)}, updated ${when(data.generated_at, false)} ${MK.tz_label}. Click a row for more.`;
    const fill = (sel, vals) => { const cur = sel.value; sel.innerHTML = sel.options[0].outerHTML + [...new Set(vals)].sort().map((v) => `<option>${esc(v)}</option>`).join(""); sel.value = cur; };
    fill($("scr-signal"), data.rows.map((r) => r.signal)); $("scr-signal").hidden = !data.rated;
    fill($("scr-sector"), data.rows.map((r) => r.sector));
    renderLabels();
    if (picks) renderPicks(picks); // both quote the screener's prices and figures
    renderPortfolio();
  }
  if (!screen) return;
  renderSegs();
  const q = $("scr-q").value.toLowerCase(), sig = $("scr-signal").value, sec = $("scr-sector").value, rated = screen.rated;
  let rows = screen.rows.filter((r) => (!q || r.symbol.toLowerCase().includes(q) || String(r.name).toLowerCase().includes(q)) &&
    (!sig || r.signal === sig) && (!sec || r.sector === sec) && (!segSel || r.segment === segSel));
  rows = rows.sort((a, b) => { const x = a[sortKey], y = b[sortKey]; if (x === y) return 0; if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1; return (x > y ? 1 : -1) * sortDir; });
  $("tbl-screener").innerHTML = `<thead><tr>${COLS.filter((c) => rated || !c[3]).map(([k, n, a]) => `<th class="sortable ${a || ""}" data-k="${k}">${n}${k === sortKey ? (sortDir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((r) => `<tr tabindex="0" data-sym="${esc(r.symbol)}">
      <td><b>${esc(r.symbol)}</b><span class="name muted" title="${esc(r.name)}">${esc(r.name)}</span></td><td><b>${rankNo(r.score)}</b></td>
      ${rated ? `<td class="l">${sigTag(r.signal)}${r.good_results ? `<br>${sigTag("Good results")}` : ""}${r.gate_note ? small(why0(r.gate_note)) : ""}${cautionTags(r)}${valTag(r)}</td>` : ""}<td>${fmt(r.price)}</td>
      <td class="l wrap">${r.segment ? `<span class="muted small">${SEG_LABEL[r.segment] || ""}</span><br>` : ""}${esc(r.sector)}</td>${rated ? `<td>${r.win_21 == null ? "–" : `${share(r.win_21)} / ${share(r.win_63)}`}</td>` : ""}
      <td class="cmp">${moveCell(r, 21)}</td><td class="cmp">${moveCell(r, 63)}</td><td class="${cls(r.year_pct)}">${pct(r.year_pct, 0)}</td><td>${pct(r.from_high_pct, 0)}</td><td class="l">${results(r)}</td>
      <td>${rankNo(r.score_momentum)}</td>${rated ? `<td>${rankNo(r.score_steady)}</td>` : ""}<td>${rankNo(r.score_value)}</td><td>${rankNo(r.score_quality)}</td>
      <td>${fmt(r.fair_value)}${rated ? "" : valTag(r)}</td><td class="${cls(r.upside_pct)}">${r.fv_confidence === "unreliable" ? '<span class="muted" title="Its inputs contradict each other">unreliable</span>' : pct(r.upside_pct, 1)}</td><td>${fmt(r.pe, 1)}</td>
      <td class="sep cmp">${r.low_10d ? `${range(r.low_10d, r.high_10d)}<br><span class="muted">±${fmt(100 * (r.high_10d / r.low_10d - 1) / 2, 1)}%</span>` : "–"}</td>
      <td class="cmp" title="${r.opt_iv ? `At-the-money implied vol ${fmt(100 * r.opt_iv, 1)}% a year, ${esc(r.opt_iv_date || "")}` : "No option prices for this stock"}">${r.opt_low_10d ? `${range(r.opt_low_10d, r.opt_high_10d)}<br><span class="muted">±${fmt(1.645 * r.opt_move_10d_pct, 1)}%</span>` : '<span class="muted">–</span>'}</td>
      <td class="cmp" title="${r.street_low ? `Analysts' range ${fmt(r.street_low)}–${fmt(r.street_high)}; a 12-month view` : ""}">${r.street_target ? `${fmt(r.street_target)}<br><span class="${cls(r.street_upside_pct)}" style="font-size:11px">${pct(r.street_upside_pct, 1)}</span>` : '<span class="muted">–</span>'}</td>
      <td class="l cmp">${r.street_label ? `${esc(r.street_label)}<br><span class="muted">${fmt(r.street_n, 0)} analysts</span>` : '<span class="muted">–</span>'}</td></tr>`).join("") + "</tbody>";
}
$("tbl-screener").addEventListener("click", (e) => {
  const th = e.target.closest("th[data-k]");
  if (th) { const k = th.dataset.k; sortDir = k === sortKey ? -sortDir : -1; sortKey = k; renderScreener(); }
});
["scr-q", "scr-signal", "scr-sector"].forEach((id) => $(id).addEventListener("input", () => renderScreener()));

/* ---------------- Stock drawer ---------------- */
let stockChart = null, currentSym = null;
/* The stock model forecasts horizons 1, 2, 5, 10 and 15 sessions; fill the sessions
   in between (log-linear) so the cone spans its true width on the time axis. */
function sessionPath(fc, spot, lastDate, sessions = []) {
  const hs = Object.keys(fc).map(Number).sort((a, b) => a - b);
  if (!hs.length || !spot || !lastDate) return [];
  const Q = ["q05", "q25", "q50", "q75", "q95"];
  const at = (h) => (h === 0 ? Object.fromEntries(Q.map((q) => [q, spot])) : fc[String(h)]);
  const knots = [0, ...hs], out = [];
  for (let k = 1; k <= hs[hs.length - 1]; k++) {
    const hi = knots.find((h) => h >= k), lo = knots[knots.indexOf(hi) - 1] ?? hi;
    const w = hi === lo ? 1 : (k - lo) / (hi - lo), a = at(lo), b = at(hi);
    out.push({ d: sessions[k - 1] || addBusinessDays(lastDate, k), ...Object.fromEntries(Q.map((q) => [q, Math.exp((1 - w) * Math.log(a[q]) + w * Math.log(b[q]))])) });
  }
  return out;
}
function addBusinessDays(dateStr, n) {
  const d = new Date(dateStr + "T00:00:00Z");
  while (n > 0) { d.setUTCDate(d.getUTCDate() + 1); if (d.getUTCDay() !== 0 && d.getUTCDay() !== 6) n--; }
  return d.toISOString().slice(0, 10);
}
function md(text) {
  const lines = esc(text).split("\n"); let html = "", inList = false;
  for (let ln of lines) {
    ln = ln.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(^|\s)_(.+?)_(\s|$)/g, "$1<i>$2</i>$3");
    if (/^\s*[-*•]\s+/.test(ln)) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${ln.replace(/^\s*[-*•]\s+/, "")}</li>`; continue; }
    if (inList) { html += "</ul>"; inList = false; }
    const h = ln.match(/^(#{1,4})\s+(.*)/);
    if (h) html += `<h3>${h[2]}</h3>`; else if (ln.trim()) html += `<p>${ln}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}
async function openStock(sym) {
  currentSym = sym;
  $("drawer").classList.add("open"); $("drawer-bg").classList.add("open"); $("drawer").scrollTop = 0;
  $("d-title").textContent = sym; $("d-sub").textContent = STATIC ? "Loading…" : "Training this stock's forecast model… (a few seconds the first time)";
  $("d-tiles").innerHTML = ""; $("d-look").hidden = true;
  $("d-report-body").innerHTML = '<span class="muted">Not generated yet.</span>';
  const id = MK.id;
  let d = null, cl = null;
  try { d = await api(mq(`/api/stock/${encodeURIComponent(sym)}`)); } catch (e) {
    if (!(STATIC && e.status === 404)) { $("d-sub").textContent = `Failed to load: ${e.message}`; return; }
    cl = await closesFor(id).catch(() => null); // no page of its own: show what the screener knows
  }
  if (sym !== currentSym || id !== MK.id) return; // the user opened another stock meanwhile
  if (d?.error) { $("d-sub").textContent = d.error; return; }
  const f = d?.fundamentals || {}, r = { ...(d?.screen || {}), ...(rowOf(sym) || {}) }, rated = r.win_21 != null;
  if (r.low_21 && r.price && r.dn_21 === undefined) for (const h of [21, 63]) r[`dn_${h}`] = 100 * (r[`low_${h}`] / r.price - 1);
  $("d-title").textContent = `${sym}${f.longName || r.name ? ` · ${f.longName || r.name}` : ""}`;
  $("d-sub").textContent = [r.segment ? SEG_LABEL[r.segment] : "", f.sector || r.sector, f.industry || r.industry, `prices in ${MK.currency_symbol}`,
    r.earnings_date ? `next results ${dayOf(r.earnings_date)}${r.earnings_source === "estimate" ? " (estimate)" : ""}${r.earnings_in_sessions != null ? `, in ${plural(r.earnings_in_sessions, "session")}` : ""}` : ""].filter(Boolean).join(" · ") +
    (d ? "" : ". The published site keeps full pages (forecast, fundamentals, scored headlines) for about 40 stocks: the top of each segment, the picks and the model portfolio. For the others this is what the screener knows.");
  const fc10 = d?.forecast?.["10"], K = screen?.ranking;
  $("d-tiles").innerHTML = (rated ?
      statTile("Rank", `${rankNo(r.score)} <span class="muted" style="font-size:14px">of 100</span>`, `${sigTag(r.signal)}<br>momentum ${rankNo(r.score_momentum)} · steadiness ${rankNo(r.score_steady)}${K ? ` · close of ${dayOf(K.as_of)}` : ""}`) +
      statTile("Made money in the tests", `${share(r.win_21)} / ${share(r.win_63)}`, `after 1 / 3 months, stocks labelled ${esc(r.signal)}; average ${pct(r.avg_21, 1)} / ${pct(r.avg_63, 1)} after costs${r.giant ? "<br>figures for the 100 most traded companies, where only the bottom of the list told anything" : ""}`)
    : statTile("Label", "Not rated", screen?.rated ? "too short a price history to rank" : "no ranking we tested worked on US stocks") +
      statTile("In 10 sessions", fc10 ? range(fc10.q05, fc10.q95) : "–", fc10 ? `90% range from this stock's own model · P(up) ${pp(fc10.p_up)}${fc10.shrink === 0 ? ", no proven edge" : ""}` : "")) +
    statTile("Likely range in 3 months", range(r.low_63, r.high_63), r.low_63 ? `8 cases in 10, from ${fmt(r.price)} (${pct(r.dn_63, 0)} to ${pct(100 * (r.high_63 / r.price - 1), 0)})<br>in 1 month ${range(r.low_21, r.high_21)}` : "") +
    statTile("Fair value", fmt(r.fair_value), r.fv_confidence === "unreliable" ? "its inputs contradict each other: don't rely on it" : `${pct(r.upside_pct, 1)} against the price of ${fmt(r.price)}${rated ? " · not part of the rank" : ""}${r.valuation_status === "reviewed" ? " · news-checked" : r.valuation_status === "review_needed" ? " · shock not yet checked" : ""}`);
  const look = [...(rated ? [`<b>What the tested rule does with a stock here:</b> ${esc(ruleText(r))}`] : []), ...(r.good_results ? ["<b>The market has just liked its results.</b> Such stocks were bought at the next open and sold 63 sessions later in the tests; 63% made money, 6% on average."] : []),
    ...(r.cautions || []).map((c) => `<b>Look twice:</b> ${c.link ? `<a href="${esc(c.link)}" target="_blank" rel="noopener noreferrer">${esc(c.text)}</a>` : esc(c.text)}.`)];
  $("d-look").hidden = !look.length; $("d-look").innerHTML = look.map((t) => `<p>${t}</p>`).join("");
  if (!stockChart) { stockChart = makeChart($("chart-stock"), { timeVisible: false }); bindReadout(stockChart, $("ro-stock")); }
  $("d-legend").hidden = !d;
  $("d-chart-title").textContent = d ? "Price and the likely range for 15 sessions" : "Closing prices, the last six months";
  if (d) {
    const cand = d.history.map((b) => ({ time: localDate(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
    const lastDate = cand[cand.length - 1]?.time;
    const path = sessionPath(d.forecast || {}, cand[cand.length - 1]?.close, lastDate, d.next_sessions);
    setForecast(stockChart, cand, path, "d");
    stockChart.chart.timeScale().setVisibleLogicalRange({ from: cand.length - 110, to: cand.length + path.length + 2 });
  } else {
    const c = cl?.closes?.[sym] || [];
    setForecast(stockChart, [], [], "d");
    stockChart.median.setData(c.map((v, i) => ({ time: cl.dates[i], value: v })).filter((x) => x.value != null));
    stockChart.chart.timeScale().fitContent();
  }
  const evs = d ? d.events : cl?.events?.[sym];
  $("d-events").innerHTML = events(evs, 14) || '<div class="empty">Nothing in the last month: no exchange filing and no headline that names the company.</div>';
  const mcap = (x) => MK.id === "IN" ? `₹${fmt(x / 1e7, 0)} cr` : x >= 1e12 ? `$${fmt(x / 1e12, 2)}T` : `$${fmt(x / 1e9, 1)}B`;
  const F = [["Market cap", f.marketCap, mcap], ["P/E (TTM)", f.trailingPE ?? r.pe, (x) => fmt(x, 1)], ["Forward P/E", f.forwardPE ?? r.fwd_pe, (x) => fmt(x, 1)],
    ["Price / book", f.priceToBook ?? r.pb, (x) => fmt(x, 2)], ["EV / EBITDA", f.enterpriseToEbitda, (x) => fmt(x, 1)], ["ROE", f.returnOnEquity ?? r.roe, pp], ["Net margin", f.profitMargins ?? r.margin, pp],
    ["Operating margin", f.operatingMargins, pp], ["Debt / equity", f.debtToEquity ?? r.de, (x) => fmt(x, 0)], ["Revenue growth", f.revenueGrowth ?? r.rev_growth, pp], ["Earnings growth", f.earningsGrowth ?? r.eps_growth, pp],
    ["Dividend yield", f.dividendYield ?? r.div_yield, (x) => fmt(x, 2) + "%"], ["Beta", f.beta ?? r.beta, (x) => fmt(x, 2)], ["Analyst target", f.targetMeanPrice ?? r.street_target, (x) => fmt(x)],
    ["Analysts", f.numberOfAnalystOpinions ?? r.n_analysts, (x) => fmt(x, 0)], ["52-week range", f.fiftyTwoWeekLow, () => `${fmt(f.fiftyTwoWeekLow)}–${fmt(f.fiftyTwoWeekHigh)}`]];
  $("d-val").innerHTML = valuationHtml(r) || '<span class="muted">Not in the screener universe.</span>';
  $("d-fund").innerHTML = F.filter(([, v]) => v !== undefined && v !== null).map(([n, v, g]) => `<div><span>${n}</span>${g(v)}</div>`).join("") +
    (d?.summary ? `<div style="grid-column:1/-1"><span>Business</span>${esc(d.summary.slice(0, 600))}</div>` : "");
  $("d-report-card").hidden = !d || (STATIC && !d.report); $("d-news-card").hidden = !d;
  if (d?.report) $("d-report-body").innerHTML = md(d.report.text) + `<p class="muted">Written by ${esc(d.report.by)}, ${when(d.report.generated_at)} ${MK.tz_label}</p>`;
  $("d-news").innerHTML = d ? newsList(d.news) || '<div class="empty">No recent headlines matched this stock.</div>' : "";
}
function closeDrawer() { $("drawer").classList.remove("open"); $("drawer-bg").classList.remove("open"); }
$("d-close").onclick = closeDrawer; $("drawer-bg").onclick = closeDrawer;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
$("d-report").onclick = async () => {
  if (!currentSym) return;
  $("d-report-body").innerHTML = '<span class="muted">Writing report… this can take up to a minute with an LLM.</span>';
  try { const r = await api(mq(`/api/stock/${encodeURIComponent(currentSym)}/report`), { method: "POST" });
    $("d-report-body").innerHTML = md(r.text) + `<p class="muted">Written by ${esc(r.by)}</p>`; }
  catch (e) { $("d-report-body").textContent = `Failed: ${e.message}`; }
};

/* ---------------- News / alerts / backtests ---------------- */
function newsList(items) {
  return (items || []).map((i) => `<div class="news-item"><div class="score ${cls(i.sentiment)}">${i.sentiment >= 0 ? "+" : ""}${i.sentiment.toFixed(2)}
      <div class="src">impact ${pp(i.impact)}</div></div><div>${i.link ? `<a href="${esc(i.link)}" target="_blank" rel="noopener noreferrer">${esc(i.title)}</a>` : esc(i.title)}
      <div class="src">${esc(i.source)} · ${when(i.published)}${(i.symbols || []).length ? " · " + i.symbols.map(esc).join(", ") : ""} · scored by ${esc(i.scored_by)}</div></div></div>`).join("");
}
function renderNews(n) {
  if (!n) return;
  $("news-sub").textContent = `${n.items.length} recent headlines. Sentiment runs from −1 to +1; impact is the estimated relevance to prices.`;
  $("news-list").innerHTML = newsList(n.items) || '<div class="empty">No headlines yet.</div>';
}
let onPhone = false; // whether alerts also go somewhere outside this page
function renderAlerts(a, channels) {
  const out = (channels || []).filter((c) => c !== "browser");
  $("alert-sub").innerHTML = out.length ? `Alerts go to ${esc(out.join(", "))} and are listed here.`
    : `${dot("warn")} <b>Phone alerts are off,</b> so alerts are only listed here. To get them on your phone: install the free <a href="https://ntfy.sh" target="_blank" rel="noopener noreferrer">ntfy</a> app, subscribe to a topic with a name nobody would guess, and save that name as <b>NTFY_TOPIC</b> ` +
      (STATIC ? "in the GitHub repository, under Settings → Secrets and variables → Actions. It works from the next refresh on." : "in the .env file, then restart.");
  const meta = (id) => MARKETS.find((m) => m.id === id) || MK, at = (x) => `${when(x.created, true, meta(x.market))} ${esc(meta(x.market).tz_label)}`;
  $("tbl-alerts").innerHTML = !a?.length ? emptyRow("No alerts yet.") : `<thead><tr><th class="l wide">Time</th><th class="l wide">Market</th><th class="l wide">Type</th><th class="l">Alert</th><th class="l wide">Delivered</th></tr></thead><tbody>` +
    a.map((x) => `<tr><td class="l wide">${at(x)}</td><td class="l wide">${esc(x.market ? meta(x.market).name : "–")}</td><td class="l wide">${esc(x.kind)}</td>
      <td class="l wrap alert"><span class="narrow muted">${at(x)}</span><b>${esc(x.title)}</b><span class="muted">${esc(x.body)}</span></td>
      <td class="l wide">${esc(String(x.delivered || "").replace("browser", "this page").replace(/,/g, ", "))}</td></tr>`).join("") + "</tbody>";
}
let evidence = null, bench = null;
/* The study behind the labels, next to what the labels have done since they went live. */
function renderEvidence(e) {
  if (e) evidence = e;
  const ev = evidence;
  if (!ev) return;
  const rated = !!ev.labels;
  $("ev-tried").hidden = !rated;
  $("ev-title").textContent = rated ? "What each label went on to do" : "Why US stocks have no buy label";
  if (!rated) {
    const u = ev.us || {}, rows = [["21/2013-19", "1 month, 2013–19"], ["21/2020-26", "1 month, 2020–26"], ["63/2013-19", "3 months, 2013–19"], ["63/2020-26", "3 months, 2020–26"]].filter(([k]) => u[k]);
    $("ev-sub").textContent = usNote();
    $("tbl-ev").innerHTML = rows.length ? `<thead><tr><th class="l">Held for</th><th>Top 10 against the average of the list</th><th>t</th></tr></thead><tbody>` +
      rows.map(([k, n]) => `<tr><td class="l">${n}</td><td class="${cls(u[k].top_10_excess_pct)}">${pct(u[k].top_10_excess_pct, 2)}</td><td>${tnum(u[k].t)}</td></tr>`).join("") + "</tbody>" : "";
    $("ev-note").innerHTML = '<p class="muted">The test used today\'s list of 86 companies, which are survivors, and that flatters any rule. It still found nothing.</p>';
    return;
  }
  const live = bench?.equities?.labels || {}, P = ["2016-19", "2020-23", "2024-26"], L = Object.keys(LABELS);
  const n = (o) => (o ? `<td>${share(o["profitable %"])}</td><td class="${cls(o["avg net %"])}">${pct(o["avg net %"], 1)}</td><td><span class="${Math.abs(o.t) >= 2 ? cls(o["excess %"]) : ""}">${pct(o["excess %"], 1)}</span> <span class="muted small">t ${tnum(o.t)}</span></td>` : "<td>–</td><td>–</td><td>–</td>");
  const now = (l) => { const o = live["21"]?.labels?.[l]; return o ? `<td>${share(o.up_pct)}</td><td class="${cls(o.excess_pct)}">${pct(o.excess_pct, 1)}</td>` : '<td class="muted">–</td><td class="muted">–</td>'; };
  const of = (set, l, h) => (l === "Good results" ? (set === "labels" ? ev.results?.up?.[h] : null) : ev[set]?.[h]?.[l]);
  const line = (set, l) => { const a = of(set, l, "21"), b = of(set, l, "63"); return !a ? "" : `<tr><td class="l">${sigTag(l)}</td>${n(a.all)}${n(b?.all)}${P.map((k) => `<td class="${cls(b?.[k]?.["excess %"])}">${pct(b?.[k]?.["excess %"], 1)}</td>`).join("")}${set === "labels" ? now(l) : "<td></td><td></td>"}</tr>`; };
  $("ev-sub").innerHTML = `${fmt(ev.companies, 0)} companies from NSE's own daily files, ${ev.from} to ${dayOf(ev.to, { month: "long", year: "numeric" })}, those that later collapsed or were delisted included; bought at the next open, ${fmt(ev.cost_pct, 2)}% costs. ` +
    `"Against the average" is the lead over the average stock in the same weeks, and t says how sure it is: under 2 can be luck.`;
  $("tbl-ev").innerHTML = `<thead><tr><th class="l" rowspan="2">Label</th><th colspan="3" class="c">After 1 month (21 sessions)</th><th colspan="3" class="c">After 3 months (63 sessions)</th><th colspan="3" class="c">3 months, against the average, by period</th><th colspan="2" class="c">Live, after 1 month</th></tr>
    <tr>${"<th>Made money</th><th>Average</th><th>Against the average</th>".repeat(2)}${P.map((k) => `<th>${k.replace("-", "–")}</th>`).join("")}<th>Made money</th><th>Against the average</th></tr></thead><tbody>` +
    `<tr class="group"><td colspan="12">Every company in the test</td></tr>${L.map((l) => line("labels", l)).join("")}` +
    `<tr class="group"><td colspan="12">The 100 most traded companies only: the big banks, Reliance, TCS and the like</td></tr>${L.map((l) => line("largest", l)).join("")}</tbody>`;
  $("ev-note").innerHTML = `<p><b>What it can and can't do.</b> The bottom of the list is the surest part: it lagged in all three periods. The top led clearly until 2023; since 2024 its lead has been smaller, and could be luck. Among the 100 most traded companies the top of the list did no better than the average, so a buy label on a large bank or a Nifty heavyweight says little.</p>` +
    (live["21"] ? `<p class="muted">Live figures: ${plural(live["21"].days, "day")} of labels that are a month old. Neighbouring days overlap, so they count for far fewer independent tests.</p>` : `<p class="muted">The live columns fill once the first labels are a month old. They are measured exactly as in the test.</p>`);
  const D = ev.dips || {}, W = ev.waiting || {}, G = ev.book?.largest_only || {}, N5 = ev.book?.periods?.["Nifty 500"] || {}, up = ev.results?.up?.["63"]?.all || {}, down = ev.results?.down?.["63"]?.all || {}, US = ev.us || {};
  const y = (o) => P.map((k) => fmt(o[k]?.a_year_pct, 0)).join(", ");
  const tried = [
    ["A target and a stop a few percent away, out after 10 sessions", "crit", "Dropped", "This app's own plan until December. Over 13 years it made between −0.2% and +0.1% a trade after costs, whichever stocks it was used on: gains were cut at about 3.5% while losses ran to about 4%."],
    ["Waiting for a lower price before buying", "crit", "Not used", `An order one typical day's range below the price earned ${pct(W.limit_avg_pct, 1)} a signal over a month; buying at the next open earned ${pct(W.open_avg_pct, 1)}. The best stocks tend not to come back.`],
    ["Buying at the close instead of the open", "off", "No difference", "The model portfolio made 29.0% a year buying at the day's close and 28.9% buying at its open. Between the two, the stocks slipped 0.36% on average (0.17% since 2024), so hurrying at the bell gains nothing. Sales did as well at the open."],
    ["Buying dips in strong stocks", "warn", "For timing only", `${share(D.won_pct)} of trades won, but only ${pct(D.avg_net_pct, 2)} on average. See Swing trades.`],
    ["Buy and sell levels fitted to each stock's past year", "crit", "Dropped", "The first Swing trades tab. It showed 58–59% winners; on years it had not seen, 31–37% won."],
    ["Stop-losses on the portfolio", "off", "Not used", "A wide stop (four typical days' range) changed nothing that matters. A tighter one (two and a half) traded far more and made less in two periods of three. The weekly review sells instead."],
    ["Staying out while the market is weak", "off", "Not used", "The average stock did as well in the month after a weak market as after a strong one: +0.8% against +1.1% in 2013–23, +2.2% against 0.0% in 2024–26."],
    ["Models that learn from past prices", "off", "Not used", "Linear models and boosted trees, mixed into the score, made less than the plain ranking in two periods of three. An earlier version looked brilliant until we found it had been given a hint of the future; its results were thrown away."],
    ["Only the 100 most traded companies", "off", "No edge", `The same rule made ${y(G)}% a year in the three periods, the Nifty 500 ${y(N5)}%.`],
    ["Avoiding stocks whose results the market disliked", "good", "Used", `They lagged the average stock by ${fmt(Math.abs(down["excess %"]), 1)}% over the next three months (t ${tnum(down.t)}). A stock on the buy list waits until its next results.`],
    ["Buying stocks whose results the market liked", "good", "Used", `They led it by ${fmt(up["excess %"], 1)}% (t ${tnum(up.t)}); ${share(up["profitable %"])} made money over three months.`],
    ["Fair value far above the price", "off", "Not testable", "There is no free record of what each company's figures looked like at the time. So it is shown for information and not counted in the rank."],
    ["The same ranking on 86 large US companies", "crit", "No edge", `The top 10 lagged the list by ${fmt(Math.abs(US["21/2013-19"]?.top_10_excess_pct), 1)}% to ${fmt(Math.abs(US["21/2020-26"]?.top_10_excess_pct), 1)}% a month. US stocks get no buy label.`],
  ];
  $("tbl-tried").innerHTML = `<thead><tr><th class="l">Idea</th><th class="l">Verdict</th><th class="l">What the data showed</th></tr></thead><tbody>` +
    tried.map(([a, k, v, t]) => `<tr><td class="l wrap" style="min-width:200px"><b>${a}</b></td><td class="l">${dotTag([k, v])}</td><td class="l wrap" style="min-width:320px">${t}</td></tr>`).join("") + "</tbody>";
}
/* daily_h5 -> "Close 5 sessions ahead", intraday_h12 and intraday_12bars -> "1 hour ahead" */
function testName(k) {
  if (k === "daily") return "Closes, 1 to 10 sessions ahead";
  const [, kind, h] = k.match(/^(daily|intraday)_(?:h?(\d+)(?:bars)?|to_close)$/) || [];
  if (!kind) return k;
  if (!h) return "During the day, to the close";
  if (kind === "daily") return +h === 1 ? "Next session's close" : `Close ${h} sessions ahead`;
  const min = 5 * h;
  return min < 60 ? `${min} minutes ahead` : min < 360 ? `${plural(min / 60, "hour")} ahead` : "A full session ahead";
}

function renderBacktests(bt, track) {
  const res = bt?.index?.results;
  if (res) {
    const rows = Object.entries(res).filter(([, v]) => !v.error), num = (x, d) => (x == null ? "–" : fmt(x, d));
    // results saved before the open was taken into account booked gaps nobody could trade: not shown
    const traded = (k, v) => k.startsWith("intraday") || v.hit_rate_from_open != null;
    // forecasts made every bar overlap: 2,175 of them over 30 sessions are 30 outcomes, not 2,175
    const some = (x, n, least) => (n != null && n < least ? '<span class="muted" title="Too few separate outcomes to judge">too few</span>' : pp(x));
    $("tbl-bt").innerHTML = `<thead><tr><th class="l">Forecast of</th><th title="Forecasts whose outcomes share nothing with each other">Separate outcomes</th><th title="Outcomes that fell inside the 90% range">90% range held</th>
      <th title="Up or down, counted from the last close">Direction right</th><th title="The same calls, counted from the next open: what was left to trade">Right from the open on</th><th title="Calls with P(up) of at least 55% or at most 45%, from the open where there is one">…when confident</th>
      <th title="Probability score against always saying 50%: above 0 is better than a coin flip">Skill vs a coin flip</th><th title="Buying or selling short on every confident call, after costs">Trading it</th><th>A trade</th><th title="Two or more would be hard to put down to luck">t</th><th>Worst fall</th><th>Buy &amp; hold</th><th class="l">Period</th></tr></thead><tbody>` +
      rows.map(([k, v]) => `<tr><td class="l">${esc(testName(k))}</td><td title="${fmt(v.n_predictions, 0)} forecasts in all">${v.n_separate == null ? "–" : fmt(v.n_separate, 0)}</td><td>${pp(v.band90_coverage)}</td><td>${some(v.direction_hit_rate, v.n_separate, 100)}</td>
        <td>${v.hit_rate_from_open == null ? "–" : some(v.hit_rate_from_open, v.n_separate, 100)}</td><td>${v.n_separate_confident == null ? "–" : some(v.confident_hit_rate_from_open ?? v.confident_hit_rate, v.n_separate_confident, 50)}</td><td>${num(v.brier_skill_vs_coin, 3)}</td>
        ${traded(k, v) ? `<td class="${cls(v.strategy_total_return)}">${pct(100 * v.strategy_total_return, 1)}</td><td>${v.avg_trade_pct == null ? "–" : pct(v.avg_trade_pct, 2)}</td><td>${num(v.t_trade, 1)}</td><td>${pct(100 * v.strategy_max_drawdown, 1)}</td>` : "<td>–</td><td>–</td><td>–</td><td>–</td>"}
        <td>${pct(100 * v.buy_hold_total_return, 1)}</td><td class="l muted">${dayOf(v.start.slice(0, 10), { month: "short", year: "numeric" })} – ${dayOf(v.end.slice(0, 10), { month: "short", year: "numeric" })}</td></tr>`).join("") + "</tbody>";
  } else {
    $("tbl-bt").innerHTML = `<tbody><tr><td class="empty">${esc(bt?.status || "Backtests are running in the background…")}</td></tr></tbody>`;
  }
  const op = bt?.index?.open;
  $("bt-open").textContent = op ? ` The open itself can partly be foreseen: over ${fmt(op.n, 0)} sessions the side of the gap was right ${pp(op.side_right)} of the time (${pp(op.side_right_big)} when a large one was expected), with a usual miss of ${fmt(op.typical_miss_pct, 2)}%. Nobody can buy at the last close to collect it.` : "";
  const s = bt?.screener, fs = s?.factor_sleeves;
  $("factors-more").textContent = MK.rated ? " The ranking's own test, on every company there was, is at the top of this page." : "";
  $("tbl-factors").innerHTML = fs?.rules ? `<thead><tr><th class="l">Rule (top ${fs.names} names, held ${fs.holding_days} sessions, since ${esc(fs.start)})</th>
      <th>CAGR</th><th>Sharpe</th><th>Max drawdown</th><th>Beat the list</th><th>Turnover</th></tr></thead><tbody>` +
      Object.entries(fs.rules).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td class="${cls(v.cagr)}">${pct(100 * v.cagr, 1)}</td><td>${fmt(v.sharpe, 2)}</td>
        <td>${pct(100 * v.max_drawdown, 1)}</td><td>${v.win_rate_vs_benchmark == null ? "–" : pp(v.win_rate_vs_benchmark)}</td>
        <td>${v.turnover == null ? "–" : pp(v.turnover)}</td></tr>`).join("") + "</tbody>" : emptyRow("Worked out once a day with the backtests.");
  const tr = Object.entries(track || {});
  $("tbl-track").innerHTML = tr.length ? `<thead><tr><th class="l">Forecast of</th><th>Forecasts scored</th><th title="A forecast is made at every refresh: many of them end on the same day">Days they fell on</th><th>Direction hit rate</th><th>Inside 50% band</th><th>Inside 90% band</th><th>Mean abs. error</th></tr></thead><tbody>` +
    tr.map(([h, g]) => `<tr><td class="l">${esc(testName(h))}</td><td>${fmt(g.n, 0)}</td><td>${g.days == null ? "–" : fmt(g.days, 0)}</td><td>${g.days != null && g.days < 60 ? '<span class="muted" title="Too few separate days to judge">too few</span>' : pp(g.direction_hit_rate)}</td><td>${pp(g.band50_coverage)}</td><td>${pp(g.band90_coverage)}</td><td>${fmt(g.mean_abs_error_pct, 2)}%</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="empty">No forecasts have matured yet. Leave the app running.</td></tr></tbody>';
}

const WAY_OUT = { rank: "fell out of the top 30%", time: "time was up", target: "target", stop: "stop", withdrawn: "withdrawn" };
function renderSignals(sig) {
  const sm = sig?.summary || {}, old = sig?.old || {}, ranked = (r) => r.signal === "Buy list" || r.signal === "Good results";
  $("sig-sum").textContent = (MK.rated ? `Every stock that joins the buy list is bought on paper at the next open and sold when a weekly review finds it under rank 70; one whose results the market liked is sold after 63 sessions. After costs, no real orders. ` +
      (sm.closed ? `${recordText(sm)}; ${sm.open} open. ` : `${sm.open || 0} open, none closed yet. `) : "US stocks get no signals any more: no ranking we tested worked on them. ") +
    (old.closed || old.open ? `Before that, signals came with a target, a stop and a limit of 10 sessions: ${old.closed ? recordText(old) : "none closed"}${old.open ? `; ${old.open} still open, followed to their end` : ""}.` : "");
  const all = [...(sig?.open || []).map((r) => ({ ...r, state: "open" })), ...(sig?.closed || [])];
  const row = (r) => `${openRow(r)}<td class="l"><b>${esc(r.symbol)}</b></td><td class="l">${esc(String(r.signal).replace(/ candidate$/, ""))}</td><td class="l">${dayOf(r.entry_date)}</td><td>${money(r.entry, 2)}</td>
      <td class="l">${r.exit_date ? dayOf(r.exit_date) : r.due_date ? `<span class="muted">by ${dayOf(r.due_date)}</span>` : '<span class="muted">open</span>'}</td><td>${money(r.exit, 2)}</td><td class="l">${esc(r.outcome ? WAY_OUT[r.outcome] || r.outcome : "open")}</td>
      <td class="${cls(r.ret)}">${r.ret != null ? pct(100 * r.ret, 1) : "–"}</td><td class="${cls(r.excess)}">${r.excess != null ? pct(100 * r.excess, 1) : "–"}</td></tr>`;
  const block = (title, rows) => (rows.length ? `<tr class="group"><td colspan="9">${title}</td></tr>${rows.slice(0, 60).map(row).join("")}` : "");
  $("tbl-signals").innerHTML = all.length ? `<thead><tr><th class="l">Stock</th><th class="l">Signal</th><th class="l">Bought</th><th>At</th><th class="l">Sold</th><th>At</th><th class="l">Why</th><th>Return</th><th>Against the index</th></tr></thead><tbody>` +
    block("By the ranking", all.filter(ranked)) + block("Before the ranking: target, stop, 10 sessions", all.filter((r) => !ranked(r))) + "</tbody>" : emptyRow("No signals yet.");
}

function renderOptionTrades(ot) {
  if (!ot || ot.error) { $("otr-sum").textContent = ot?.error || ""; $("tbl-otrades").innerHTML = ""; return; }
  const sm = ot.summary || {};
  const few = sm.closed < 30; // "win rate 100%" on three trades would only mislead
  $("otr-sum").textContent = (sm.closed ? `${sm.closed} settled, ${sm.open} open. ${few ? `${Math.round(sm.closed * sm.win_rate)} made money` : `Win rate ${pp(sm.win_rate)}`}, total ${money(sm.total_pnl, 0)}, ` +
    `average ${money(sm.avg_pnl, 0)} per lot against ${money(sm.avg_expected_pnl, 0)} expected.${few ? " That is far too few to judge: go by the backtest below." : ""}`
    : `${sm.open || 0} open; none settled yet.`) +
    " One position per day and expiry, taken after 10:00 IST when the top strategy's expected value is positive after slippage; held to expiry and settled at the level NSE uses (since 7 December the Nifty's average from 15:00 to 15:30, not its official close), net of costs.";
  const legs = (r) => r.legs.map((l) => `${l.side === "BUY" ? "+" : "−"}${l.strike}${l.type === "C" ? "CE" : "PE"} @${Number(l.fill).toFixed(1)}`).join(" ");
  const rows = [...(ot.open || []).map((r) => ({ ...r, state: "open" })), ...(ot.closed || [])];
  $("tbl-otrades").innerHTML = rows.length ? `<thead><tr><th class="l">Strategy</th><th>Opened</th><th>Expiry</th><th class="l">Legs (per unit)</th><th>Spot</th>
    <th>Premium/lot</th><th>Expected</th><th>Settle</th><th>P&amp;L/lot</th></tr></thead><tbody>` +
    rows.slice(0, 60).map((r) => `<tr><td class="l">${esc(r.strategy)}</td><td>${esc(r.entry_date)}</td><td>${esc(r.expiry)}</td>
      <td class="l">${esc(legs(r))}</td><td>${fmt(r.entry_spot, 0)}</td><td class="${cls(r.net_premium)}">${money(r.net_premium, 0)}</td>
      <td>${money(r.expected_pnl, 0)}</td><td>${r.settle != null ? fmt(r.settle, 1) : "open"}</td>
      <td class="${cls(r.pnl)}">${r.pnl != null ? money(r.pnl, 0) : "–"}</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="empty">No paper trades yet. The desk takes one each trading day after 10:00 IST when its top strategy has a positive expected value.</td></tr></tbody>';
}

function renderOptionBacktest(bt) {
  if (!bt || bt.error) {
    $("obt-sum").textContent = bt?.error ? `Not available: ${bt.error}` :
      "Runs once a day on NSE's end-of-day F&O files (real option prices); the first run downloads every file since July 2024.";
    $("tbl-obt").innerHTML = ""; return;
  }
  const n = bt.max_sessions || 5;
  $("obt-sum").textContent = `${bt.start} to ${bt.end}, ${bt.days_ranked} trading days. Each day the desk ranked the strategies for the next weekly expiry ` +
    `against that day's closing premiums, using only what its model knew at the close and no view on direction; positions are held to expiry and settled at the level NSE settled at, ` +
    `after slippage and ₹${bt.cost_per_leg} per leg. The live desk trades only expiries 1-${n} sessions away. ` +
    `t is the average divided by its standard error, counting expiries rather than trades: below about 2 the result could well be luck.`;
  const tcell = (t) => t == null ? "–" : `<span class="${Math.abs(t) >= 2 ? cls(t) : "muted"}">${tnum(t)}</span>`;
  const row = (name, st, strong) => !st || !st.trades ? "" : `<tr${strong ? ' class="strong"' : ""}><td class="l">${esc(name)}</td><td>${st.trades}</td>
    <td>${pp(st.win_rate)}</td><td class="${cls(st.total_pnl)}">${money(st.total_pnl, 0)}</td><td class="${cls(st.avg_pnl)}">${money(st.avg_pnl, 0)}</td>
    <td>${money(st.worst, 0)}</td><td>${money(st.max_drawdown, 0)}</td>
    <td class="${cls(st.return_on_risk)}">${st.return_on_risk == null ? "–" : (100 * st.return_on_risk).toFixed(1) + "%"}</td><td>${tcell(st.t_stat)}</td></tr>`;
  const ev = bt.expected_vs_realised || {};
  const always = Object.entries(bt.always || {}).sort((a, b) => (b[1].total_pnl || 0) - (a[1].total_pnl || 0));
  const bys = Object.entries(bt.by_sessions || {}).map(([k, st]) =>
    row(`Desk, entered ${k}${k === "3" ? "+" : ""} session${k === "1" ? "" : "s"} before expiry`, st)).join("");
  $("tbl-obt").innerHTML = `<thead><tr><th class="l">Rule</th><th>Trades</th><th>Win rate</th><th>Total P&amp;L/lot</th><th>Average</th>
    <th>Worst</th><th>Max drawdown</th><th>Return on risk</th><th>t</th></tr></thead><tbody>` +
    row(`Desk as it trades live: expected value positive, expiry 1-${n} sessions away`, bt.desk, true) +
    (ev.avg_expected == null ? "" : `<tr><td class="l muted" colspan="9">Its expected P&amp;L was ${money(ev.avg_expected, 0)} per trade; it made ${money(ev.avg_realised, 0)}.</td></tr>`) +
    row("Desk, any expiry", bt.desk_any_expiry) + bys + row("Desk's top pick every day", bt.desk_every_day) +
    always.map(([k, st]) => row(`Always: ${k}`, st)).join("") + "</tbody>";
}

/* ---------------- status, loading, live updates ---------------- */
function renderStatus(st) {
  if (st.markets) { MARKETS = st.markets; renderSwitch(); }
  const me = MARKETS.find((m) => m.id === MK.id);
  const open = me ? me.open : st.market_open;
  $("mkt-dot").className = `dot ${st.status === "ok" ? (open ? "good" : "off") : "warn"}`;
  $("mkt-label").textContent = st.status === "ok" ? `${MK.exchange} ${open ? "open" : "closed"}` : st.status === "refreshing" ? "Refreshing…" : st.status === "error" ? "Refresh failed, retrying" : "Warming up models…";
  const dh = st.data || {};
  const live = [dh.stream?.connected ? "streaming quotes" : null,
                dh.yahoo?.paused_seconds ? `Yahoo paused ${dh.yahoo.paused_seconds}s (rate limit)` : null,
                dh.options?.source ? `options: ${dh.options.source}` : null].filter(Boolean).join(" · ");
  $("src-label").textContent = st.data_mode ? `Data: ${st.data_mode}${live ? " · " + live : ""}${st.llm?.grok ? " · Grok on" : ""}${st.llm?.claude ? " · Claude on" : ""}` : "";
  $("upd-label").textContent = !st.updated_at ? "" : STATIC ? `Updated ${when(st.updated_at)} ${MK.tz_label} · refreshes every 10 min in market hours`
    : `Updated ${when(st.updated_at, false)} ${MK.tz_label}` + (st.next_refresh ? ` · next ${when(st.next_refresh, false)}` : "");
  if (st.disclaimer) $("disclaimer").textContent = st.disclaimer;
  renderNotice(st);
}

/* ---------------- market switch ---------------- */
function renderSwitch() {
  $("mkt-switch").innerHTML = MARKETS.map((m) => `<button class="seg" data-m="${esc(m.id)}" aria-pressed="${m.id === MK.id}"
    title="${esc(m.exchange)} ${m.open ? "open" : "closed"} · ${esc(m.open_time)}–${esc(m.close_time)} ${esc(m.tz_label)}">
    <span class="dot ${m.open ? "good" : "off"}" aria-hidden="true"></span>${esc(m.id === "IN" ? "India" : m.id)} · ${esc(m.index_name)}</button>`).join("");
}
function applyMarket(m) {
  MK = m;
  localStorage.setItem("qs.market", m.id);
  const u = new URL(location.href); u.searchParams.set("market", m.id); history.replaceState(null, "", u);
  document.title = `QuantScreener · ${m.index_name}`;
  $("tab-index").textContent = `${m.index_name} forecast`;
  $("tab-options").hidden = !m.has_options;
  $("spot-label").textContent = m.index_name;
  $("h-intraday").textContent = `Intraday: last 3 sessions and the next ${m.bars_per_session} five-minute bars`;
  $("cues-sub").textContent = m.cues_blurb || "";
  $("scr-title").textContent = m.rated ? "The ranking, stock by stock" : `Stock screener, ${m.universe_name}`;
  for (const id of ["tab-portfolio", "tab-swing"]) $(id).hidden = !m.rated;
  $("news-title").textContent = `${m.name} market news`;
  $("bt-title").textContent = `${m.index_name} walk-forward backtests`;
  $("flows").hidden = m.id !== "IN";
  if (document.querySelector(".tab.active")?.hidden) $("tab-index").click();
  screen = null; followup = null; picks = null; pf = null; evidence = null; bench = null; closesOf = {}; segSel = "";
  $("own-out").innerHTML = ""; ["scr-q", "scr-signal", "scr-sector"].forEach((id) => { $(id).value = ""; });
  for (const ch of [charts.intraday, charts.daily, stockChart]) if (ch) ch.fitted = false;
  renderSwitch();
}
$("mkt-switch").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-m]"); if (!b || b.dataset.m === MK.id) return;
  const m = MARKETS.find((x) => x.id === b.dataset.m); if (!m) return;
  closeDrawer(); applyMarket(m); loadAll(true);
});

let loading = false, again = false, warmTimer = null;
async function loadAll(force = false) {
  if (loading) { again = again || force; return; }
  loading = true; clearTimeout(warmTimer);
  const id = MK.id;
  document.querySelector("main").classList.add("stale"); // hold the previous render, no skeleton flash
  try {
    const st = await api(mq("/api/status")); renderStatus(st);
    onPhone = (st.channels || []).some((c) => c !== "browser");
    if (st.status !== "ok" && !st.updated_at) { warmTimer = setTimeout(() => loadAll(), 4000); return; }
    const [fc, opt, mkt, news, alerts, bt, track, sig] = await Promise.all([
      api(mq("/api/forecast")), MK.has_options ? api(mq("/api/options")) : null, api(mq("/api/market")), api(mq("/api/news")),
      api("/api/alerts"), api(mq("/api/backtests")), api(mq("/api/track-record")), api(mq("/api/signals"))]);
    if (id !== MK.id) return; // the user switched markets while this was loading
    renderIndex(fc, mkt.cues, mkt.flows, news); renderNews(news);
    if (MK.has_options) {
      renderOptions(opt);
      api(mq("/api/option-trades")).then((ot) => { renderOptionTrades(ot); renderOptionBacktest(ot.backtest); }).catch(() => {});
    }
    renderAlerts(alerts, st.channels); announceNew(alerts); renderBacktests(bt, track); renderSignals(sig);
    const later = (path, show) => api(mq(path)).then((x) => { if (id === MK.id) show(x); }).catch((e) => console.warn(path, e.message));
    later("/api/benchmarks", (b) => { bench = b; renderCompare(b); renderEvidence(); });
    api("/api/costs").then(renderCosts).catch(() => {});
    later("/api/evidence", renderEvidence);
    later("/api/picks", renderPicks);
    later("/api/followup", (f) => { followup = f; renderFollowup(f); });
    if (MK.rated) { later("/api/portfolio", renderPortfolio); later("/api/swing", renderSwing); }
    try { const scr = await api(mq("/api/screener")); if (id === MK.id) renderScreener(scr); }
    catch (e) { $("scr-sub").textContent = "Screener is still computing…"; $("tbl-screener").innerHTML = ""; }
  } catch (e) {
    console.error(e);
  } finally {
    document.querySelector("main").classList.remove("stale");
    loading = false;
    if (again) { again = false; loadAll(); }
  }
}

function toast(title, body) {
  const el = document.createElement("div"); el.className = "toast";
  el.innerHTML = `<b>${esc(title)}</b>${esc(body)}`; $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 15000);
}
function announce(title, body) {
  toast(title, body);
  try { if ("Notification" in window && Notification.permission === "granted") new Notification(title, { body }); } catch (e) { /* phone browsers refuse this from a page */ }
}
/* The published site has no live stream, so an open page looks for alerts newer than the last one it saw. */
function announceNew(list) {
  if (!STATIC || !list?.length) return;
  const seen = Number(localStorage.getItem("qs.alert")) || 0, newest = Math.max(...list.map((x) => x.id));
  if (seen) list.filter((x) => x.id > seen).slice(0, 3).reverse().forEach((x) => announce(x.title, x.body));
  if (newest !== seen) localStorage.setItem("qs.alert", newest);
}
async function refreshMarkets() {
  try { MARKETS = (await api("/api/markets")).markets; renderSwitch(); } catch (e) { /* keep the last state */ }
}
function connectStream() {
  const es = new EventSource("/api/stream");
  es.addEventListener("update", (e) => {
    const d = JSON.parse(e.data || "{}");
    if (!d.market || d.market === MK.id) loadAll(); else refreshMarkets();
  });
  es.addEventListener("alert", (e) => {
    const d = JSON.parse(e.data); announce(d.title, d.body);
  });
  es.onerror = () => { es.close(); setTimeout(connectStream, 5000); };
}

document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll("section.view").forEach((s) => s.classList.toggle("active", s.id === `view-${b.dataset.view}`));
  requestAnimationFrame(flushFits);
}));
$("btn-refresh").onclick = async () => { $("btn-refresh").disabled = true; try { await api(mq("/api/refresh"), { method: "POST" }); await loadAll(); } finally { $("btn-refresh").disabled = false; } };
$("btn-test").onclick = async () => { const r = await api("/api/alerts/test", { method: "POST" }); toast("Test alert sent", `Delivered via: ${r.delivered.join(", ")}`); };
$("btn-notify").onclick = async () => {
  if (!("Notification" in window)) { toast("Notifications unavailable", "This browser does not support desktop notifications."); return; }
  const p = await Notification.requestPermission(); toast("Notifications", p === "granted" ? "On while this page is open in a tab." : "Permission was not granted.");
};
async function boot() {
  try {
    const r = await api("/api/markets");
    MARKETS = r.markets;
    const want = (new URLSearchParams(location.search).get("market") || localStorage.getItem("qs.market") || r.default).toUpperCase();
    applyMarket(MARKETS.find((m) => m.id === want) || MARKETS.find((m) => m.id === r.default) || MARKETS[0]);
  } catch (e) { console.error(e); }
  loadAll();
  if (STATIC) {
    ["btn-refresh", "btn-test", "d-report"].forEach((id) => { $(id).hidden = true; });
  } else connectStream();
}
boot();
setInterval(loadAll, STATIC ? 60000 : 120000); // the published site polls; the app's stream may drop
