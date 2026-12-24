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
  s1: css("--series-1"), s2: css("--series-2"), up: css("--good"), down: css("--critical"),
  // Opaque composites of the forecast hue over the surface (≈10% and ≈25% washes).
  // Opaque fills let stacked area series paint a band without double-blending.
  band90: "#1c242e", band50: "#1f344b",
};
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (x) => (x === null || x === undefined || Number.isNaN(Number(x))) ? null : Number(x);
const fmt = (x, d) => { x = num(x); if (x === null) return "–"; if (d === undefined) d = Math.abs(x) < 1000 ? 2 : 0;
  return x.toLocaleString(MK.locale, { minimumFractionDigits: d, maximumFractionDigits: d }); };
const pct = (x, d = 2) => { x = num(x); return x === null ? "–" : `${x >= 0 ? "+" : ""}${x.toFixed(d)}%`; };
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

/* ---------------- Index forecast view ---------------- */
// a scheduled event (rate decision, inflation or jobs report, Budget): name and local time
const evShort = (e) => { const w = String(e.when).split(" "); return `${String(e.name).replace(/ \(.*\)$/, "")} (${w[0]} ${w[w.length - 1]})`; };
const evTag = (e) => `<span class="tag ev" title="${esc(e.name)}, ${esc(e.when)} ${esc(MK.tz_label)}"><span class="dot warn"></span>${esc(evShort(e))}</span>`;

function tile(el, row, evs = []) {
  if (!row) { el.innerHTML = ""; return; }
  // every event that lands before this close is inside the outcome, but not inside the bands
  const before = evs.filter((e) => e.session <= row.date);
  el.innerHTML = `
    <div class="label">${esc(row.name)} · ${esc(row.date)}</div>
    <div class="value">${fmt(row.median, 0)} <span class="${cls(row.median_change_pct)}" style="font-size:14px">${pct(row.median_change_pct)}</span></div>
    <div class="meta">50%: ${fmt(row.low50, 0)}–${fmt(row.high50, 0)} · 90%: ${fmt(row.low90, 0)}–${fmt(row.high90, 0)}</div>
    <div class="prob"><span>P(up) ${pp(row.p_up)}</span><span class="meter" role="img" aria-label="Probability up ${pp(row.p_up)}"><span style="width:${100 * row.p_up}%"></span></span></div>` +
    (before.length ? `<div class="meta ev-line" title="Scheduled events before this close. The bands do not include them; option prices do."><span class="dot warn"></span>Before this close: ${esc(before.map(evShort).join(", "))}</div>` : "");
}

function renderIndex(fc, cues, flows, news) {
  ensureCharts();
  const spotCue = (cues || []).find((c) => c.symbol === MK.index_symbol);
  $("spot").textContent = fmt(fc.spot, 1);
  $("spot-delta").textContent = spotCue ? pct(spotCue.change_pct) : ""; $("spot-delta").className = `delta ${cls(spotCue?.change_pct)}`;
  $("spot-meta").textContent = `Last bar ${when(fc.last_bar)} ${MK.tz_label}`;
  const rows = fc.headline?.rows || [];
  const evs = fc.events || [];
  ["h0", "h1", "h2"].forEach((id, i) => tile($(id), rows[i], evs));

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
      fc.daily.path.map((p) => `<tr><td>${esc(p.date)}${p.label ? ` <span class="muted">(${esc(p.label)})</span>` : ""}${evs.filter((e) => e.session === p.date).map((e) => `<br>${evTag(e)}`).join("")}</td><td>${fmt(p.q50, 0)}</td>
        <td class="${cls(p.q50 - spot)}">${pct(100 * (p.q50 / spot - 1))}</td><td>${fmt(p.q25, 0)}–${fmt(p.q75, 0)}</td>
        <td>${fmt(p.q05, 0)}–${fmt(p.q95, 0)}</td><td>${pp(p.p_up)}</td></tr>`).join("") + "</tbody>";
  }
  const sk = [];
  for (const [name, block] of [["Intraday (5-min bars)", fc.intraday?.skill], ["Daily (sessions)", fc.daily?.skill]]) {
    for (const [h, m] of Object.entries(block || {})) sk.push({ name, h, ...m });
  }
  $("tbl-skill").innerHTML = `<thead><tr><th>Model</th><th>Horizon</th><th>Edge used</th><th>Val. hit rate</th><th>Val. IC</th><th>Error vs no-change</th></tr></thead><tbody>` +
    sk.map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.h)}</td><td>${pp(r.shrink)}</td><td>${r.shrink > 0 ? pp(r.val_hit_rate) : "–"}</td>
      <td>${fmt(r.val_ic, 3)}</td><td>${pp(r.val_mse_vs_zero)}</td></tr>`).join("") + "</tbody>";

  $("tbl-cues").innerHTML = `<thead><tr><th>Market</th><th>Last</th><th>Change</th></tr></thead><tbody>` + (cues || []).map((c) =>
    `<tr><td>${esc(c.name)}</td><td>${fmt(c.price)}</td><td class="${cls(c.change_pct)}">${pct(c.change_pct)}</td></tr>`).join("") + "</tbody>";
  $("flows").hidden = MK.id !== "IN";
  $("flows").textContent = flows ? `FII net ${inr(flows.fii_net)} cr · DII net ${inr(flows.dii_net)} cr (${flows.date || "latest"})` : "FII/DII flows unavailable";
  if (news) {
    const s = news.sentiment;
    $("sent-sub").innerHTML = `Aggregate sentiment <b class="${cls(s.score)}">${s.score >= 0 ? "+" : ""}${s.score.toFixed(2)}</b> (−1 to +1, confidence ${pp(s.confidence)}, ${s.n} headlines). It nudges the 1-day median by up to 0.15σ.`;
    $("brief").textContent = news.brief ? `${news.brief.text}\n\n— ${news.brief.by}, ${when(news.brief.at, false)} ${MK.tz_label}` :
      "Add XAI_API_KEY to .env for a live Grok market brief (web + X search). The top headlines are below.\n\n" +
      news.items.slice(0, 6).map((i) => `• ${i.title}`).join("\n");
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
  const deskNote = (dk.max_sessions ? (dk.active ? ` The paper desk trades this expiry (${dk.sessions_to_expiry} session${dk.sessions_to_expiry === 1 ? "" : "s"} away).`
    : ` The paper desk is waiting: it trades only expiries 1-${dk.max_sessions} sessions away (this one: ${dk.sessions_to_expiry}).`) : "") +
    (bt.trades ? ` In the backtest on real NSE prices (${bt.trades} trades, ${bt.start} to ${bt.end}) the desk made ${inr(bt.avg_realised)} a trade vs ${inr(bt.avg_expected)} expected,` +
      ` ${pct(bt.return_on_risk == null ? null : 100 * bt.return_on_risk, 1)} on risk, t ${tnum(bt.t_stat)}${bt.t_stat != null && Math.abs(bt.t_stat) < 2 ? " (below 2: could be luck)" : ""}.` : "") +
    ((dk.events || []).length ? ` Before expiry: ${dk.events.map((e) => `${e.name} (${e.when} ${MK.tz_label})`).join("; ")}. Option prices include these events; the forecast's range does not.` : "");
  $("opt-sub").textContent = `${o.vol_view}. Forecast median at expiry ${fmt(o.forecast_median, 0)}. Lot size ${o.lot_size}.${deskNote} ` +
    `Support (put OI): ${s.support.map((x) => fmt(x.strike, 0)).join(", ")} · Resistance (call OI): ${s.resistance.map((x) => fmt(x.strike, 0)).join(", ")}.`;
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

/* ---------------- Costs ---------------- */
const usd = (x, d = 2) => (x == null ? "–" : `$${Number(x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d })}`);
const OUTCOME = { target: ["good", "Target hit"], stop: ["crit", "Stopped out"], time: ["off", "Closed after 10 sessions"],
  open: ["warn", "Open"], "not entered": ["off", "Not entered"], waiting: ["off", "Not started"], "no data": ["off", "No prices"], error: ["off", "Error"] };
const outcomeTag = (s) => { const [k, label] = OUTCOME[s] || ["off", s]; return `<span class="tag"><span class="dot ${k === "crit" ? "" : k}" style="${k === "crit" ? "background:var(--critical)" : ""}"></span>${esc(label)}</span>`; };

function renderPicks(p) {
  if (!p) return;
  const L = p.latest, S = p.stats, cur = MK.currency_symbol;
  const t = (label, value, meta = "") => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
  const iv = L?.index;
  $("picks-tiles").innerHTML =
    t("Picks today", L && p.is_today ? fmt(L.picks.length, 0) : "–", L && p.is_today ? `made ${when(L.made_at)} ${MK.tz_label}${L.before_open ? ", before the open" : ""}` : "today's list is written in the hour before the open") +
    t(`${esc(MK.index_name)} next session`, iv ? pp(iv.p_up) + " up" : "–", iv ? `median ${fmt(iv.median, 0)}, 90% range ${fmt(iv.low90, 0)}–${fmt(iv.high90, 0)}` : "") +
    t("Closed picks", S.closed ? `${fmt(S.hit_target, 0)} / ${fmt(S.closed, 0)} hit target` : "–",
      (S.closed ? `win rate ${pp(S.win_rate)} · average ${pct(S.avg_return_pct, 1)} · ${fmt(S.hit_stop, 0)} stopped, ${fmt(S.timed_out, 0)} timed out` : "none closed yet") +
      (S.not_entered ? ` · ${fmt(S.not_entered, 0)} not entered (opened past the stop or target)` : "") +
      Object.entries(S.by_segment || {}).filter(([, v]) => v.closed).map(([k, v]) => `<br>${SEG_LABEL[k]}: ${pp(v.win_rate)} won, average ${pct(v.avg_return_pct, 1)} (${v.closed})`).join("")) +
    t("Open picks", fmt(S.open, 0), S.open ? `average so far ${pct(S.open_avg_return_pct, 1)}` : "");
  const R = p.rules;
  $("picks-title").textContent = L ? `Picks for ${L.date}${p.is_today ? " (today)" : " (latest list)"}` : "Today's picks";
  $("picks-sub").innerHTML = `${R.per_segment ? `Up to ${R.per_segment} each of the large-, mid- and small-cap` : `Up to ${R.max_picks} of the screener's`} buy candidates with a reward/risk of at least ${R.min_reward_risk} and no results due within ${R.hold_sessions} sessions, best score first. ` +
    `Buy inside the entry zone, then exit at the target or the stop, or after ${R.hold_sessions} sessions. ` +
    (iv?.headline ? `<br>${esc(iv.headline)}` : "") + ` <span class="muted">Model output, not investment advice.</span>`;
  const head = `<thead><tr><th class="l">Stock</th><th class="l">Signal</th><th>Score</th><th>Price at pick</th><th>Buy zone</th><th>Target</th><th>Stop</th><th>R/R</th><th>Fair value</th><th class="l">Why</th><th class="l">Now</th><th>Return</th></tr></thead>`;
  const row = (x, date) => `<tr data-sym="${esc(x.symbol)}" tabindex="0" style="cursor:pointer">
      <td class="l">${date ? `<span class="muted">${esc(date)}</span> ` : ""}<b>${esc(x.symbol)}</b><br><span class="muted" style="font-size:11px">${esc(x.name || "")}</span></td>
      <td class="l">${sigTag(x.signal, true)}</td><td>${fmt(x.score, 1)}</td><td>${fmt(x.price)}</td>
      <td>${fmt(x.entry_low)}–${fmt(x.entry_high)}</td><td>${fmt(x.target)}</td><td>${fmt(x.stop)}</td><td>${fmt(x.reward_risk, 2)}</td>
      <td>${fmt(x.fair_value)} <span class="${cls(x.upside_pct)}" style="font-size:11px">${pct(x.upside_pct, 0)}</span></td>
      <td class="l" style="max-width:280px;white-space:normal;font-size:12px">${esc(x.why)}</td>
      <td class="l">${outcomeTag(x.status)}${x.exit_date && x.status !== "open" ? `<br><span class="muted" style="font-size:11px">${esc(x.exit_date)}${x.note ? ", " + esc(x.note) : ""}</span>` : ""}</td>
      <td class="${cls(x.return_pct)}">${x.return_pct != null ? pct(x.return_pct, 1) : "–"}</td></tr>`;
  const grouped = (picks, date) => { let last = null; return picks.map((x) => {
    const g = x.segment && x.segment !== last ? `<tr class="group"><td colspan="12">${SEG_LABEL[x.segment] || esc(x.segment)}</td></tr>` : "";
    last = x.segment; return g + row(x, date); }).join(""); };
  $("tbl-picks").innerHTML = L && L.picks.length ? head + "<tbody>" + grouped(L.picks) + "</tbody>"
    : `<tbody><tr><td class="l muted">${L ? "No stock passed the bar on this day. Sitting out is a pick too." : `No list yet. The first one is written in the hour before the next ${esc(MK.name)} open.`}</td></tr></tbody>`;
  const hist = (p.history || []).flatMap((d) => d.picks.map((x) => row(x, d.date)));
  $("tbl-picks-hist").innerHTML = hist.length ? head + "<tbody>" + hist.join("") + "</tbody>" : `<tbody><tr><td class="l muted">No earlier lists yet.</td></tr></tbody>`;
}
for (const id of ["tbl-picks", "tbl-picks-hist"]) {
  $(id).addEventListener("click", (e) => { const tr = e.target.closest("tr[data-sym]"); if (tr) openStock(tr.dataset.sym); });
  $(id).addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-sym]"); if (tr && e.key === "Enter") openStock(tr.dataset.sym); });
}

function renderSwing(s) {
  if (!s) return;
  const R = s.rules || {}, rows = s.setups || [];
  $("swing-sub").innerHTML = rows.length
    ? `${rows.length} of the ${fmt(s.considered, 0)} stocks with every strong signal also swing enough to trade. Put a buy order at the dip level, sell at the rebound level, and keep the stop. ` +
      `<b>In buy zone</b> means the price is at the dip level now. Updated ${when(s.generated_at)} ${MK.tz_label}. <span class="muted">Model output, not investment advice.</span>`
    : `No stock has every strong signal and a reliable swing right now${s.considered ? ` (${fmt(s.considered, 0)} had the signals; none swung reliably enough)` : ""}. This list fills when both line up.`;
  const head = `<thead><tr><th class="l">Stock</th><th class="l">Signal</th><th>Price</th><th>Buy at (dip)</th><th>Sell at</th><th>Stop</th><th>Swing</th><th>R/R</th><th>Daily range</th><th class="l">Past year, same rule</th><th class="l">Now</th></tr></thead>`;
  $("tbl-swing").innerHTML = rows.length ? head + "<tbody>" + rows.map((x) => { const h = x.history; return `<tr data-sym="${esc(x.symbol)}" tabindex="0" style="cursor:pointer">
      <td class="l"><b>${esc(x.symbol)}</b>${x.segment ? ` <span class="muted" style="font-size:11px">${SEG_LABEL[x.segment] || ""}</span>` : ""}<br><span class="muted" style="font-size:11px">${esc(x.name || "")}</span></td>
      <td class="l">${sigTag(x.signal, true)}<br><span class="muted" style="font-size:11px">score ${fmt(x.score, 0)} · P(up) ${pp(x.p_up_10d)} · fair value ${pct(x.upside_pct, 0)}</span></td>
      <td>${fmt(x.price)}</td>
      <td><b>${fmt(x.buy_at)}</b><br><span class="muted" style="font-size:11px">${pct(x.to_buy_pct, 1)} · ${pp(x.p_touch_5d)} chance in ${R.touch_sessions || 5} sessions</span></td>
      <td><b>${fmt(x.sell_at)}</b></td><td>${fmt(x.stop)}<br><span class="muted" style="font-size:11px">−${fmt(x.risk_pct, 1)}%</span></td>
      <td class="up">+${fmt(x.swing_pct, 1)}%</td><td>${fmt(x.reward_risk, 2)}</td><td>${fmt(x.atr_pct, 1)}%</td>
      <td class="l">${fmt(h.trades, 0)} trades · ${pp(h.win_rate)} won<br><span class="muted" style="font-size:11px">avg ${pct(h.avg_return_pct, 1)} in ~${fmt(h.avg_days, 0)} sessions · worst ${pct(h.worst_pct, 1)}</span></td>
      <td class="l">${x.in_zone ? '<span class="tag"><span class="dot good"></span>In buy zone</span>' : '<span class="tag"><span class="dot off"></span>Wait for the dip</span>'}</td></tr>`; }).join("") + "</tbody>"
    : `<tbody><tr><td class="l muted">Nothing qualifies right now.</td></tr></tbody>`;
  $("swing-method").innerHTML = `<p><b>Strong signals, all of them:</b> a buy or strong-buy rating from the screener, a fair value above the price, the model's 10-session odds of a rise at 50% or better, the price above its 200-day average, no results due within ${R.hold || 10} sessions, and no unexplained or structural price shock.</p>` +
    `<p><b>Levels from the stock's own swings:</b> how far below and above its 20-day average it has travelled over the last ${R.window || 120} sessions. Buy where it dipped ${pp(R.q_buy)} of the time or less, sell where it rose ${pp(1 - (R.q_sell ?? 0.85))} of the time or more (or at the 10-session target if nearer), stop below its deepest dips (${pp(R.q_stop)}) and half a daily range under the buy. The levels move with the price at every refresh.</p>` +
    `<p><b>Past year, same rule:</b> each stock's last ${R.lookback || 250} sessions replayed with exactly these levels: buy when the day's low reached the buy level set the evening before, then sell at the sell level or the stop, or after ${R.hold || 10} sessions, net of ${fmt(100 * (R.cost_round_trip || 0), 2)}% costs. A day that touched both counts as a loss. Only stocks with at least ${R.min_trades || 4} past trades, ${pp(R.min_win)} or more won, a positive average and a swing of ${R.min_swing_pct || 3}% or more are listed, best average first.</p>` +
    `<p class="muted">The record is each stock's own history, picked because it looks good, so expect live results to be weaker. The chance of the dip arriving assumes no drift. A phone alert goes out when a listed stock reaches its buy level.</p>`;
}
for (const id of ["tbl-swing", "tbl-followup"]) {
  $(id).addEventListener("click", (e) => { const tr = e.target.closest("tr[data-sym]"); if (tr) openStock(tr.dataset.sym); });
  $(id).addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-sym]"); if (tr && e.key === "Enter") openStock(tr.dataset.sym); });
}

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
function renderNotice(outages) {
  const el = $("notice"), o = (outages || [])[0];
  el.hidden = !o;
  if (!o) return;
  const where = { xai: "console.x.ai", anthropic: "console.anthropic.com" }[o.provider] || "the provider's console";
  const fix = o.status === 402 ? `Add credit at ${where} to turn it back on.` : o.status === 401 ? `Create a new key at ${where} and update the app's secret.` : `Check the account at ${where}.`;
  el.innerHTML = `<span class="dot warn"></span><b>${esc(o.name)} is off since ${esc(new Date(o.since).toLocaleDateString(MK.locale, { day: "numeric", month: "short" }))}: ${esc(o.reason)}.</b> ` +
    `Until it is back, news is scored by simple word rules and nothing checks fair values against the news. ${esc(fix)}`;
}

/* ---------------- Follow-up: every signal, and a stock you bought ---------------- */
const ACT = { exit: ["crit", "Sell"], watch: ["warn", "Don't add"], hold: ["good", "Keep to the plan"], closed: ["off", "Closed"] };
const dotTag = ([k, label]) => `<span class="tag"><span class="dot ${k === "crit" ? "" : k}" style="${k === "crit" ? "background:var(--critical)" : ""}"></span>${esc(label)}</span>`;
const part = (x) => (x == null ? '<span class="muted">–</span>' : `<span class="${cls(x)}">${pct(x, 1)}</span>`);
function renderFollowup(f) {
  if (!f) return;
  const rows = f.signals || [], open = rows.filter((x) => x.action !== "closed"), n = (a) => rows.filter((x) => x.action === a).length;
  const r = f.record || {};
  $("fu-sub").innerHTML = `${open.length} open: ${n("exit")} to sell, ${n("watch")} no longer a buy, ${n("hold")} still on plan. ` +
    (r.closed ? `Of the ${r.closed} closed so far, ${pp(r.win_rate)} made money, ${pct(100 * r.avg_return, 1)} on average${r.avg_excess_vs_index != null ? ` (${pct(100 * r.avg_excess_vs_index, 1)} against the ${esc(MK.index_name)})` : ""}. ` : "None has closed yet. ") +
    `Each move is split into what the market did, what the stock's industry did beyond that, and what the stock did on its own. You get a phone alert when the plan says sell.`;
  $("tbl-followup").innerHTML = !rows.length ? '<tbody><tr><td class="empty">No signals in the last few weeks.</td></tr></tbody>' :
    `<thead><tr><th class="l">Stock</th><th class="l">Now</th><th class="l">What to do</th><th>Signal at</th><th>Price</th><th>Move</th><th>Market</th><th>Industry</th><th>Stock itself</th><th>Stop</th><th>Target</th></tr></thead><tbody>` +
    rows.map((x) => `<tr data-sym="${esc(x.symbol)}" tabindex="0"><td class="l"><b>${esc(x.symbol)}</b><br><span class="muted" style="font-size:11px">${esc(x.signal.replace(/ candidate$/, ""))}, ${esc(x.entry_date)}</span></td>
      <td class="l">${dotTag(ACT[x.action])}</td><td class="l" style="white-space:normal;min-width:240px;font-size:12px">${esc(x.text)}</td>
      <td>${fmt(x.entry)}</td><td>${fmt(x.status === "open" ? x.price : x.exit)}</td><td><b>${part(x.return_pct)}</b></td><td>${part(x.market_pct)}</td>
      <td title="${esc(x.group || "")}">${part(x.group_pct)}</td><td>${part(x.own_pct)}</td><td>${fmt(x.stop)}</td><td>${fmt(x.target)}</td></tr>`).join("") + "</tbody>";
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
  const mv = (a) => (a[i] && a[j] ? a[j] / a[i] - 1 : null), price = paid || c[i];
  const peers = Object.keys(d.closes).filter((s) => s !== sym && d.groups[s] && d.groups[s] === d.groups[sym]).map((s) => mv(d.closes[s])).filter((x) => x != null);
  const total = c[j] / price - 1, market = mv(d.index), group = peers.length >= 4 && market != null ? peers.reduce((a, b) => a + b, 0) / peers.length - market : null;
  return { sym, from: d.dates[i], to: d.dates[j], price, last: c[j], total, market, group, groupName: d.groups[sym], peers: peers.length,
           own: market == null ? null : total - market - (group || 0) };
}
function ownText(m, row, sig) {
  const w = (x) => pct(100 * x, 1), out = [];
  const since = new Date(m.from + "T12:00:00Z").toLocaleDateString(MK.locale, { day: "numeric", month: "short", timeZone: "UTC" });
  const parts = [["the market", m.market], [m.groupName ? `its industry (${m.groupName})` : "its industry", m.group], ["the stock itself", m.own]].filter(([, v]) => v != null);
  const same = parts.filter(([, v]) => Math.sign(v) === Math.sign(m.total)).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  out.push(`${esc(m.sym)} is ${m.total < 0 ? "down" : "up"} ${fmt(Math.abs(100 * m.total), 1)}% since ${esc(since)}.` +
    (same.length && Math.abs(m.total) > 0.004 ? ` The biggest part is ${esc(same[0][0])} (${w(same[0][1])})${same[1] && Math.abs(same[1][1]) > 0.004 ? `, then ${esc(same[1][0])} (${w(same[1][1])})` : ""}.` : ""));
  if (sig) out.push(`<b>Our plan:</b> ${esc(sig.text)}`);
  if (row) {
    const buy = /buy/i.test(row.signal);
    out.push(`<b>Our view today:</b> ${esc(row.signal)}${row.gate_note ? `, because ${esc(row.gate_note)}` : ""}. ` +
      (row.signal === "Avoid" ? "We would not hold it." : buy ? "It would still qualify today." : "We would not buy it today, so there is no case for adding to it.") +
      (row.stop_loss ? ` A purchase today would carry a stop at ${fmt(row.stop_loss)}${m.last <= row.stop_loss ? "" : ` (${pct(100 * (row.stop_loss / m.last - 1), 1)})`}.` : ""));
  }
  return out;
}
let followup = null;
$("own-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const sym = $("own-sym").value.trim().toUpperCase().replace(/\.(NS|BO)$/, ""), day = $("own-date").value, paid = Number($("own-price").value) || null, id = MK.id;
  $("own-out").innerHTML = '<span class="muted">Checking…</span>';
  try {
    const m = splitMove(await closesFor(id), sym, day, paid);
    if (id !== MK.id) return;
    if (m.error) { $("own-out").innerHTML = `<p class="muted">${esc(m.error)}</p>`; return; }
    const row = (screen?.rows || []).find((r) => r.symbol === sym), sig = (followup?.signals || []).filter((x) => x.symbol === sym && x.action !== "closed").pop();
    const line = (n, v, note = "") => `<tr><td class="l">${n}${note ? ` <span class="muted">${note}</span>` : ""}</td><td>${v == null ? "–" : `<span class="${cls(v)}">${pct(100 * v, 1)}</span>`}</td></tr>`;
    $("own-out").innerHTML = ownText(m, row, sig).map((t) => `<p class="verdict">${t}</p>`).join("") +
      `<table class="parts"><tbody>${line("Market", m.market, esc(MK.index_name))}${line("Industry beyond the market", m.group, m.group == null ? "too few of its peers followed" : `${esc(m.groupName)}, ${m.peers} others`)}` +
      `${line("The stock itself", m.own, "including the difference between your price and that day's close")}${line(`Your purchase at ${fmt(m.price)}, now ${fmt(m.last)}`, m.total)}</tbody></table>`;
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
    `<thead><tr><th class="l">Index</th><th class="l">Horizon</th><th class="l">Source</th><th>Closes</th><th>90% range held</th><th>50% range held</th><th>Quantile loss</th><th>Ours better by</th><th>P(up) Brier: source / ours</th></tr></thead><tbody>` +
    sc.map((r) => `<tr><td class="l">${esc((live?.indices || []).find((ix) => ix.symbol === r.symbol)?.name || r.symbol)}</td><td class="l">${esc(r.lead)}</td>
      <td class="l">${r.source === "ours" ? "<b>" + esc(names.ours || "Ours") + "</b>" : esc(names[r.source] || r.source)}</td><td>${fmt(r.n, 0)}</td>
      <td>${pp(r.band90_coverage)}</td><td>${pp(r.band50_coverage)}</td><td>${fmt(r.pinball_pct, 3)}%</td>
      <td class="${cls(r.ours_better_by)}">${r.ours_better_by == null ? "–" : pct(100 * r.ours_better_by, 0)}</td>
      <td>${r.brier == null ? "–" : `${fmt(r.brier, 3)} / ${fmt(r.brier_ours, 3)}`}</td></tr>`).join("") + "</tbody>";
  const eq = b?.equities;
  if (eq) {
    const rk = eq.ranking || {}, rg = eq.ranges || {};
    const ic = (k, n) => rk[k] ? `${n} ${fmt(rk[k].mean_ic, 3)}${rk[k].t_stat != null ? ` (t ${fmt(rk[k].t_stat, 1)})` : ""}` : null;
    const parts = [ic("ours", "our 10-day forecast"), ic("street", "Street consensus upside"), ic("fair_value", "our fair-value upside")].filter(Boolean);
    const rng = ["ours", "options"].filter((k) => rg[k]).map((k) => `${k === "ours" ? "ours" : "options"} held ${pp(rg[k].coverage90)} at an average width of ${fmt(rg[k].avg_width_pct, 1)}%`);
    $("cmp-eq").textContent = eq.snapshots_scored ? `Stocks, 10 sessions ahead (${eq.snapshots_scored} daily snapshots scored): rank correlation with the actual returns, ${parts.join("; ")}. 90% ranges: ${rng.join("; ")}.`
      : `Stocks: ${eq.snapshots_logged || 0} daily snapshot${eq.snapshots_logged === 1 ? "" : "s"} of every source's view logged${eq.first_snapshot ? ` since ${eq.first_snapshot}` : ""}; each is scored 10 sessions later (ranking against the Street's targets, ranges against the options market).`;
  }
}

/* ---------------- Screener ---------------- */
let screen = null, sortKey = "score", sortDir = -1;
const SIG = { "Strong buy candidate": "good", "Buy candidate": "good", "Hold / watch": "off", "Avoid": "crit" };
const sigTag = (s, short = false) => `<span class="tag" title="${esc(s)}"><span class="dot ${SIG[s] === "good" ? "good" : SIG[s] === "crit" ? "" : "off"}" style="${SIG[s] === "crit" ? "background:var(--critical)" : ""}"></span>${esc(short ? String(s).replace(/ candidate$/, "") : s)}</span>`;
const COLS = [
  ["symbol", "Stock", "l"], ["sector", "Sector", "l"], ["price", "Price"], ["score", "Score"], ["signal", "Signal", "l"],
  ["earnings_in_sessions", "Results", "l"], ["score_value", "Value"], ["score_quality", "Quality"], ["score_momentum", "Momentum"], ["score_ml", "ML"],
  ["fair_value", "Fair value"], ["upside_pct", "Upside"], ["pe", "P/E"], ["pred_ret_10d", "10d forecast"], ["p_up_10d", "P(up) 10d"],
  ["entry_low", "Buy zone"], ["target_10d", "Target 10d"], ["stop_loss", "Stop"], ["reward_risk", "Reward/risk"],
  // other views of the same stock, to the right of ours
  ["low_10d", "Our 10d range (90%)", "sep"], ["opt_move_10d_pct", "Options 10d range (90%)"],
  ["street_upside_pct", "Street target"], ["street_rating", "Street rating", "l"],
];
/* News check of the fair value: a recent shock and what the review found. */
const VFLAG = { unexplained_shock: ["warn", "Shock: news not checked"], structural_hit: ["crit", "Structural hit"],
  possible_overreaction: ["good", "Possible overreaction"] };
const valTag = (r) => {
  const f = VFLAG[r.valuation_flag];
  if (f) return `<br><span class="tag ev" title="${esc(r.valuation_note || "")}"><span class="dot ${f[0] === "crit" ? "" : f[0]}" style="${f[0] === "crit" ? "background:var(--critical)" : ""}"></span>${f[1]}</span>`;
  return r.valuation_status === "reviewed" ? `<br><span class="muted" style="font-size:11px" title="${esc(r.valuation_note || "")}">news-checked</span>` : "";
};
function valuationHtml(r) {
  if (!r || r.fair_value_base === undefined) return "";
  const legs = [[`Peers${r.peers_basis ? `: ${esc(r.peers_basis)}` : ""}`, r.fv_peers],
    [`Analysts' target${r.n_analysts ? ` (${fmt(r.n_analysts, 0)})` : ""}, discounted from 12 months out to today; may lag news`, r.fv_street]];
  const FVC = { high: "the two views agree and many analysts follow it", medium: "the two views differ somewhat", low: "only one view, or they differ a lot",
    unreliable: "the inputs contradict each other, so it isn't counted for or against the stock" };
  let h = `<div class="kv">${legs.map(([n, v]) => `<div><span>${n}</span>${v == null ? "–" : fmt(v)}</div>`).join("")}
    <div><span>Base fair value (both views blended)</span>${fmt(r.fair_value_base)}</div>
    <div><span>Confidence</span>${r.fv_confidence ? `<b>${esc(r.fv_confidence)}</b>: ${FVC[r.fv_confidence] || ""}${r.fv_note ? `. ${esc(r.fv_note)}` : ""}` : "no sound basis for a value"}</div>
    <div><span>${r.valuation_status === "reviewed" ? "After the news check" : r.valuation_status === "review_needed" ? "Used until the news is checked" : "Fair value used (no shock to check)"}</span><b>${fmt(r.fair_value)}</b> ${r.valuation_adj_pct != null ? `(${pct(r.valuation_adj_pct, 1)})` : ""}</div></div>`;
  h += `<p class="muted">Earnings, multiples and the consensus were last refreshed ${r.fundamentals_as_of ? `${when(r.fundamentals_as_of)} ${MK.tz_label}` : "at an unknown time"} (once a day). ` +
    `The news check reruns whenever material company news, a price shock or a day has passed for the top-ranked stocks; the 10-session target and stop move with the price at every refresh.</p>`;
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
    h += `<p class="muted">${esc(r.valuation_note)}. With an LLM key set (XAI_API_KEY or ANTHROPIC_API_KEY) the cause is looked up in the news and classified as structural, temporary or noise. Buy signals are held until then.</p>`;
  }
  return h;
}
const results = (r) => {
  if (!r.earnings_date) return '<span class="muted">–</span>';
  const n = r.earnings_in_sessions, d = new Date(r.earnings_date + "T12:00:00Z").toLocaleDateString(MK.locale, { day: "numeric", month: "short", timeZone: "UTC" });
  if (n === null || n === undefined) return `<span class="muted">${esc(d)}</span>`;
  const label = n === 0 ? "next session" : `in ${n} session${n === 1 ? "" : "s"}`;
  const sub = `<br><span class="muted" style="font-size:11px">${label}</span>`;
  return n <= 15 ? `<span title="Results inside the 10–15 session holding window: expect a gap"><span class="dot warn" style="margin-right:6px"></span>${esc(d)}${sub}</span>`
    : `<span class="muted">${esc(d)}</span>${sub}`;
};
let segSel = "";
const SEG_LABEL = { large: "Large cap", mid: "Mid cap", small: "Small cap" };
function renderSegs() {
  const el = $("scr-seg"), segs = MK.segments || [];
  el.hidden = !segs.length || !screen;
  if (el.hidden) return;
  const n = (s) => screen.rows.filter((r) => !s || r.segment === s).length;
  el.innerHTML = [["", "All"], ...segs.map((s) => [s.segment, s.label])].map(([k, label]) =>
    `<button class="seg" data-seg="${k}" aria-pressed="${k === segSel}" title="${k ? esc(segs.find((s) => s.segment === k).index) + (segs.find((s) => s.segment === k).source === "nse" ? "" : " (" + esc(segs.find((s) => s.segment === k).source) + ")") : "Every segment"}">${esc(label)} <span class="muted">${n(k)}</span></button>`).join("");
}
$("scr-seg").addEventListener("click", (e) => { const b = e.target.closest("button[data-seg]"); if (b) { segSel = b.dataset.seg; renderScreener(); } });
function renderScreener(data) {
  if (data) {
    screen = data;
    $("own-syms").innerHTML = data.rows.map((r) => `<option value="${esc(r.symbol)}">${esc(r.name || "")}</option>`).join("");
    const m = data.model?.["10"];
    $("scr-sub").innerHTML = `${data.rows.length} ${esc(data.universe_name || "stocks")}, prices in ${esc(MK.currency_symbol)}. Score = value 30% · quality 20% · momentum 20% · ML forecast 30%, with the ML weight scaled by its validated skill${(MK.segments || []).length ? "; each segment is ranked against itself, so a score of 80 means top-fifth among large caps, mid caps or small caps" : ""} ` +
      `(${m ? `cross-sectional IC ${fmt(m.val_ic, 3)}, edge used ${pp(m.shrink)}` : "not trained"}). A results date inside the holding window is flagged. The columns on the right are other views of the same stock: the 10-session range its options price, and Wall Street's 12-month consensus target and rating (via Yahoo). Updated ${when(data.generated_at, false)} ${MK.tz_label}. Click a row for the full analysis.`;
    const fill = (sel, vals) => { const cur = sel.value; sel.innerHTML = sel.options[0].outerHTML + [...new Set(vals)].sort().map((v) => `<option>${esc(v)}</option>`).join(""); sel.value = cur; };
    fill($("scr-signal"), data.rows.map((r) => r.signal));
    fill($("scr-sector"), data.rows.map((r) => r.sector));
  }
  if (!screen) return;
  renderSegs();
  const q = $("scr-q").value.toLowerCase(), sig = $("scr-signal").value, sec = $("scr-sector").value;
  let rows = screen.rows.filter((r) => (!q || r.symbol.toLowerCase().includes(q) || String(r.name).toLowerCase().includes(q)) &&
    (!sig || r.signal === sig) && (!sec || r.sector === sec) && (!segSel || r.segment === segSel));
  rows = rows.sort((a, b) => { const x = a[sortKey], y = b[sortKey]; if (x === y) return 0; if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1; return (x > y ? 1 : -1) * sortDir; });
  $("tbl-screener").innerHTML = `<thead><tr>${COLS.map(([k, n, a]) => `<th class="sortable ${a || ""}" data-k="${k}">${n}${k === sortKey ? (sortDir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((r) => `<tr tabindex="0" data-sym="${esc(r.symbol)}">
      <td><b>${esc(r.symbol)}</b><span class="name muted" title="${esc(r.name)}">${esc(r.name)}</span></td><td class="l wrap">${r.segment ? `<span class="muted" style="font-size:11px">${SEG_LABEL[r.segment] || ""}</span><br>` : ""}${esc(r.sector)}</td>
      <td>${fmt(r.price)}</td><td><b>${fmt(r.score, 1)}</b></td><td class="l">${sigTag(r.signal, true)}${valTag(r)}</td><td class="l">${results(r)}</td>
      <td>${fmt(r.score_value, 0)}</td><td>${fmt(r.score_quality, 0)}</td><td>${fmt(r.score_momentum, 0)}</td><td>${fmt(r.score_ml, 0)}</td>
      <td>${fmt(r.fair_value)}</td><td class="${cls(r.upside_pct)}">${pct(r.upside_pct, 1)}</td><td>${fmt(r.pe, 1)}</td>
      <td class="${cls(r.pred_ret_10d)}">${pct(100 * (r.pred_ret_10d ?? 0), 2)}</td><td>${pp(r.p_up_10d)}</td>
      <td>${fmt(r.entry_low)}–${fmt(r.entry_high)}</td><td>${fmt(r.target_10d)}</td><td>${fmt(r.stop_loss)}</td><td>${fmt(r.reward_risk, 2)}</td>
      <td class="sep cmp">${r.low_10d ? `${fmt(r.low_10d)}–${fmt(r.high_10d)}<br><span class="muted">±${fmt(100 * (r.high_10d / r.low_10d - 1) / 2, 1)}%</span>` : "–"}</td>
      <td class="cmp" title="${r.opt_iv ? `At-the-money implied vol ${fmt(100 * r.opt_iv, 1)}% a year, ${esc(r.opt_iv_date || "")}` : "No option prices for this stock"}">${r.opt_low_10d ? `${fmt(r.opt_low_10d)}–${fmt(r.opt_high_10d)}<br><span class="muted">±${fmt(1.645 * r.opt_move_10d_pct, 1)}%</span>` : '<span class="muted">–</span>'}</td>
      <td class="cmp" title="${r.street_low ? `Analysts' range ${fmt(r.street_low)}–${fmt(r.street_high)}; a 12-month view` : ""}">${r.street_target ? `${fmt(r.street_target)}<br><span class="${cls(r.street_upside_pct)}" style="font-size:11px">${pct(r.street_upside_pct, 1)}</span>` : '<span class="muted">–</span>'}</td>
      <td class="l cmp">${r.street_label ? `${esc(r.street_label)}<br><span class="muted">${fmt(r.street_n, 0)} analysts</span>` : '<span class="muted">–</span>'}</td></tr>`).join("") + "</tbody>";
}
$("tbl-screener").addEventListener("click", (e) => {
  const th = e.target.closest("th[data-k]");
  if (th) { const k = th.dataset.k; sortDir = k === sortKey ? -sortDir : -1; sortKey = k; renderScreener(); return; }
  const tr = e.target.closest("tr[data-sym]"); if (tr) openStock(tr.dataset.sym);
});
$("tbl-screener").addEventListener("keydown", (e) => { const tr = e.target.closest("tr[data-sym]"); if (tr && e.key === "Enter") openStock(tr.dataset.sym); });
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
  $("drawer").classList.add("open"); $("drawer-bg").classList.add("open");
  $("d-title").textContent = sym; $("d-sub").textContent = "Training this stock's forecast model… (a few seconds the first time)";
  $("d-report-body").innerHTML = '<span class="muted">Not generated yet.</span>';
  let d;
  try { d = await api(mq(`/api/stock/${encodeURIComponent(sym)}`)); } catch (e) {
    $("d-sub").textContent = STATIC && e.status === 404 ? "The published site has detail pages for the screener's top 12 stocks only; run the app yourself for every stock."
      : `Failed to load: ${e.message}`;
    return;
  }
  if (sym !== currentSym) return; // the user opened another stock meanwhile
  if (d.error) { $("d-sub").textContent = d.error; return; }
  const f = d.fundamentals || {}, r = d.screen || {};
  $("d-title").textContent = `${sym} · ${f.longName || ""}`;
  $("d-sub").textContent = `${f.sector || r.sector || ""} ${f.industry ? "· " + f.industry : ""} · ${MK.name}, prices in ${MK.currency_symbol} · news sentiment ${d.news_sentiment.score.toFixed(2)} (${d.news_sentiment.n} items)` +
    (r.earnings_date ? ` · next results ${r.earnings_date}${r.earnings_in_sessions !== null && r.earnings_in_sessions !== undefined ? ` (${r.earnings_in_sessions} sessions)` : ""}` : "");
  const t = (label, value, meta = "") => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
  const fc10 = d.forecast?.["10"], fc15 = d.forecast?.["15"];
  $("d-tiles").innerHTML =
    t("Composite score", r.score !== undefined ? fmt(r.score, 1) : "–", r.signal ? sigTag(r.signal) : "") +
    t("Fair value", fmt(r.fair_value), `${pct(r.upside_pct, 1)} vs price ${fmt(r.price)}${r.valuation_status === "reviewed" ? " · news-checked" : r.valuation_status === "review_needed" ? " · shock not yet checked" : ""}`) +
    t("10-session forecast", fc10 ? fmt(fc10.q50) : "–", (fc10 ? `This stock's own model: 90% ${fmt(fc10.q05)}–${fmt(fc10.q95)} · P(up) ${pp(fc10.p_up)}${fc10.shrink === 0 ? " · no proven edge" : ""}` : "") +
      (r.pred_ret_10d !== undefined && r.pred_ret_10d !== null ? `<br>Screener model: ${pct(100 * r.pred_ret_10d, 2)} · P(up) ${pp(r.p_up_10d)}` : "")) +
    t("Trade plan", r.entry_low ? `${fmt(r.entry_low)}–${fmt(r.entry_high)}` : "–", r.target_10d ? `If long: target ${fmt(r.target_10d)} · stop ${fmt(r.stop_loss)} · R/R ${fmt(r.reward_risk, 2)}<br>Recomputed at every refresh, last ${when(d.screen_generated_at)} ${MK.tz_label}` : "");
  if (!stockChart) { stockChart = makeChart($("chart-stock"), { timeVisible: false }); bindReadout(stockChart, $("ro-stock")); }
  const cand = d.history.map((b) => ({ time: localDate(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
  const lastDate = cand[cand.length - 1]?.time;
  const path = sessionPath(d.forecast || {}, cand[cand.length - 1]?.close, lastDate, d.next_sessions);
  setForecast(stockChart, cand, path, "d");
  stockChart.chart.timeScale().setVisibleLogicalRange({ from: cand.length - 110, to: cand.length + path.length + 2 });
  const mcap = (x) => MK.id === "IN" ? `₹${fmt(x / 1e7, 0)} cr` : x >= 1e12 ? `$${fmt(x / 1e12, 2)}T` : `$${fmt(x / 1e9, 1)}B`;
  const F = [["Market cap", f.marketCap, mcap], ["P/E (TTM)", f.trailingPE, (x) => fmt(x, 1)], ["Forward P/E", f.forwardPE, (x) => fmt(x, 1)],
    ["Price / book", f.priceToBook, (x) => fmt(x, 2)], ["EV / EBITDA", f.enterpriseToEbitda, (x) => fmt(x, 1)], ["ROE", f.returnOnEquity, pp], ["Net margin", f.profitMargins, pp],
    ["Operating margin", f.operatingMargins, pp], ["Debt / equity", f.debtToEquity, (x) => fmt(x, 0)], ["Revenue growth", f.revenueGrowth, pp], ["Earnings growth", f.earningsGrowth, pp],
    ["Dividend yield", f.dividendYield, (x) => fmt(x, 2) + "%"], ["Beta", f.beta, (x) => fmt(x, 2)], ["Analyst target", f.targetMeanPrice, (x) => fmt(x)],
    ["Analysts", f.numberOfAnalystOpinions, (x) => fmt(x, 0)], ["52-week range", f.fiftyTwoWeekLow, () => `${fmt(f.fiftyTwoWeekLow)}–${fmt(f.fiftyTwoWeekHigh)}`]];
  $("d-val").innerHTML = valuationHtml(r) || '<span class="muted">Not in the screener universe.</span>';
  $("d-fund").innerHTML = F.filter(([, v]) => v !== undefined && v !== null).map(([n, v, g]) => `<div><span>${n}</span>${g(v)}</div>`).join("") +
    (d.summary ? `<div style="grid-column:1/-1"><span>Business</span>${esc(d.summary.slice(0, 600))}</div>` : "");
  if (d.report) $("d-report-body").innerHTML = md(d.report.text) + `<p class="muted">Written by ${esc(d.report.by)}, ${when(d.report.generated_at)} ${MK.tz_label}</p>`;
  $("d-news").innerHTML = newsList(d.news) || '<div class="empty">No recent headlines matched this stock.</div>';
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
function renderAlerts(a, channels) {
  $("alert-sub").textContent = `Delivery channels: ${(channels || ["browser"]).join(", ")}. Configure ntfy / Telegram / email / webhook in .env.`;
  const meta = (id) => MARKETS.find((m) => m.id === id) || MK;
  $("tbl-alerts").innerHTML = `<thead><tr><th>Time</th><th class="l">Market</th><th class="l">Type</th><th class="l">Alert</th><th class="l">Delivered</th></tr></thead><tbody>` +
    (a || []).map((x) => `<tr><td>${when(x.created, true, meta(x.market))} ${esc(meta(x.market).tz_label)}</td><td class="l">${esc(x.market ? meta(x.market).name : "–")}</td><td class="l">${esc(x.kind)}</td>
      <td class="l" style="white-space:normal"><b>${esc(x.title)}</b><br><span class="muted">${esc(x.body)}</span></td><td class="l">${esc(x.delivered)}</td></tr>`).join("") + "</tbody>";
}
let sbtChart = null;
function renderBacktests(bt, track) {
  const res = bt?.index?.results;
  if (res) {
    const rows = Object.entries(res).filter(([, v]) => !v.error);
    $("tbl-bt").innerHTML = `<thead><tr><th>Test</th><th>Predictions</th><th>Hit rate</th><th>Hit rate when confident</th><th>Confident share</th>
      <th>90% band coverage</th><th title="Probability score against the test period's own up-rate (hindsight)">Brier skill</th><th title="Probability score against always saying 50%">vs coin flip</th><th>IC</th><th>Strategy return</th><th>Buy &amp; hold</th><th>Strategy Sharpe</th><th>Max drawdown</th><th class="l">Period</th></tr></thead><tbody>` +
      rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${fmt(v.n_predictions, 0)}</td><td>${pp(v.direction_hit_rate)}</td><td>${pp(v.confident_hit_rate)}</td>
        <td>${pp(v.confident_share)}</td><td>${pp(v.band90_coverage)}</td><td>${fmt(v.brier_skill, 3)}</td><td>${v.brier_skill_vs_coin == null ? "–" : fmt(v.brier_skill_vs_coin, 3)}</td><td>${fmt(v.information_coefficient, 3)}</td>
        <td class="${cls(v.strategy_total_return)}">${pct(100 * v.strategy_total_return, 1)}</td><td>${pct(100 * v.buy_hold_total_return, 1)}</td>
        <td>${fmt(v.strategy_sharpe, 2)}</td><td>${pct(100 * v.strategy_max_drawdown, 1)}</td><td class="l muted">${esc(v.start.slice(0, 10))} → ${esc(v.end.slice(0, 10))}</td></tr>`).join("") + "</tbody>";
  } else {
    $("tbl-bt").innerHTML = `<tbody><tr><td class="empty">${esc(bt?.status || "Backtests are running in the background…")}</td></tr></tbody>`;
  }
  const s = bt?.screener;
  if (s && !s.error) {
    $("sbt-sub").textContent = `${s.start} → ${s.end}: strategy CAGR ${pct(100 * s.strategy_cagr, 1)} vs universe ${pct(100 * s.benchmark_cagr, 1)}; ` +
      `Sharpe ${fmt(s.strategy_sharpe, 2)} vs ${fmt(s.benchmark_sharpe, 2)}; beat the universe in ${pp(s.win_rate_vs_benchmark)} of periods; ` +
      `max drawdown ${pct(100 * s.max_drawdown, 1)}; ${(100 * s.cost_round_trip).toFixed(2)}% round-trip cost. ${s.note}`;
    if (!sbtChart) {
      const c = LC.createChart($("chart-sbt"), { autoSize: true, layout: { background: { type: "solid", color: C.surface }, textColor: C.text },
        grid: { vertLines: { color: C.grid }, horzLines: { color: C.grid } }, rightPriceScale: { borderColor: C.axis }, timeScale: { borderColor: C.axis } });
      sbtChart = { chart: c, a: c.addLineSeries({ color: C.s1, lineWidth: 2, priceLineVisible: false }), b: c.addLineSeries({ color: C.s2, lineWidth: 2, priceLineVisible: false }) };
      c.subscribeCrosshairMove((p) => { const x = p.seriesData?.get(sbtChart.a), y = p.seriesData?.get(sbtChart.b);
        $("ro-sbt").textContent = x && y ? `${p.time}: strategy ${fmt(x.value, 3)} · universe ${fmt(y.value, 3)}` : ""; });
    }
    sbtChart.a.setData(s.equity_curve.map((e) => ({ time: e.date, value: e.strategy })));
    sbtChart.b.setData(s.equity_curve.map((e) => ({ time: e.date, value: e.benchmark })));
    fitOnce(sbtChart, $("chart-sbt"));
    const fs = s.factor_sleeves;
    $("tbl-factors").innerHTML = fs && fs.rules ? `<thead><tr><th class="l">Rule (top ${fs.names} names, held ${fs.holding_days} sessions, since ${esc(fs.start)})</th>
      <th>CAGR</th><th>Sharpe</th><th>Max drawdown</th><th>Beat the universe</th><th>Turnover</th></tr></thead><tbody>` +
      Object.entries(fs.rules).map(([k, v]) => `<tr><td class="l">${esc(k)}</td><td class="${cls(v.cagr)}">${pct(100 * v.cagr, 1)}</td><td>${fmt(v.sharpe, 2)}</td>
        <td>${pct(100 * v.max_drawdown, 1)}</td><td>${v.win_rate_vs_benchmark == null ? "–" : pp(v.win_rate_vs_benchmark)}</td>
        <td>${v.turnover == null ? "–" : pp(v.turnover)}</td></tr>`).join("") + "</tbody>" : "";
  }
  const tr = Object.entries(track || {});
  $("tbl-track").innerHTML = tr.length ? `<thead><tr><th>Horizon</th><th>Scored forecasts</th><th>Direction hit rate</th><th>Inside 50% band</th><th>Inside 90% band</th><th>Mean abs. error</th></tr></thead><tbody>` +
    tr.map(([h, g]) => `<tr><td>${esc(h)}</td><td>${g.n}</td><td>${pp(g.direction_hit_rate)}</td><td>${pp(g.band50_coverage)}</td><td>${pp(g.band90_coverage)}</td><td>${fmt(g.mean_abs_error_pct, 2)}%</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="empty">No forecasts have matured yet. Leave the app running.</td></tr></tbody>';
}

function renderSignals(sig) {
  const sm = sig?.summary || {};
  $("sig-sum").textContent = sm.closed ? `${sm.closed} closed, ${sm.open} open. Win rate ${pp(sm.win_rate)}, average ${pct(100 * sm.avg_return, 2)} per trade` +
    (sm.avg_excess_vs_index != null ? `, ${pct(100 * sm.avg_excess_vs_index, 2)} vs the index (beat it ${pp(sm.beat_index_rate)} of the time)` : "") +
    `; ${pp(sm.hit_target)} reached the target, ${pp(sm.stopped_out)} were stopped out.`
    : `${sm.open || 0} open; none closed yet. Trades close at their target, stop or after 10 sessions.`;
  const rows = [...(sig?.open || []).map((r) => ({ ...r, state: "open" })), ...(sig?.closed || [])];
  $("tbl-signals").innerHTML = rows.length ? `<thead><tr><th class="l">Stock</th><th class="l">Signal</th><th>Opened</th><th>Entry</th><th>Target</th><th>Stop</th>
    <th>Closed</th><th>Exit</th><th class="l">Outcome</th><th>Return</th><th>vs index</th></tr></thead><tbody>` +
    rows.slice(0, 60).map((r) => `<tr><td class="l">${esc(r.symbol)}</td><td class="l">${esc(r.signal)}</td><td>${esc(r.entry_date)}</td>
      <td>${money(r.entry, 2)}</td><td>${money(r.target, 2)}</td><td>${money(r.stop, 2)}</td><td>${esc(r.exit_date || (r.state === "open" ? `due ${r.due_date}` : ""))}</td>
      <td>${money(r.exit, 2)}</td><td class="l">${esc(r.outcome || "open")}</td><td class="${cls(r.ret)}">${r.ret != null ? pct(100 * r.ret, 2) : "–"}</td>
      <td class="${cls(r.excess)}">${r.excess != null ? pct(100 * r.excess, 2) : "–"}</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="empty">No buy signals yet. They are recorded each time the screener runs.</td></tr></tbody>';
}

function renderOptionTrades(ot) {
  if (!ot || ot.error) { $("otr-sum").textContent = ot?.error || ""; $("tbl-otrades").innerHTML = ""; return; }
  const sm = ot.summary || {};
  $("otr-sum").textContent = (sm.closed ? `${sm.closed} settled, ${sm.open} open. Win rate ${pp(sm.win_rate)}, total ${money(sm.total_pnl, 0)}, ` +
    `average ${money(sm.avg_pnl, 0)} per lot against ${money(sm.avg_expected_pnl, 0)} expected.`
    : `${sm.open || 0} open; none settled yet.`) +
    " One position per day and expiry, taken after 10:00 IST when the top strategy's expected value is positive after slippage; held to expiry and settled at the Nifty close, net of costs.";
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
      "Runs once a day on NSE's end-of-day F&O files (real option prices); the first run downloads about a year of files.";
    $("tbl-obt").innerHTML = ""; return;
  }
  const n = bt.max_sessions || 5;
  $("obt-sum").textContent = `${bt.start} to ${bt.end}, ${bt.days_ranked} trading days. Each day the desk ranked the strategies for the next weekly expiry ` +
    `against that day's closing premiums, using only what its model knew at the close; positions are held to expiry and settled at the Nifty close, ` +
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
  renderNotice(st.llm?.outages);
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
  $("scr-title").textContent = `Equity screener, ${m.universe_name}: best risk-reward for the next 10–15 sessions`;
  $("news-title").textContent = `${m.name} market news`;
  $("bt-title").textContent = `${m.index_name} walk-forward backtests`;
  $("flows").hidden = m.id !== "IN";
  if (!m.has_options && document.querySelector('.tab.active')?.dataset.view === "options") $("tab-index").click();
  screen = null; followup = null; closesOf = {}; segSel = "";
  $("own-out").innerHTML = ""; ["scr-q", "scr-signal", "scr-sector"].forEach((id) => { $(id).value = ""; });
  for (const ch of [charts.intraday, charts.daily, sbtChart, stockChart]) if (ch) ch.fitted = false;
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
    renderAlerts(alerts, st.channels); renderBacktests(bt, track); renderSignals(sig);
    api(mq("/api/benchmarks")).then((b) => { if (id === MK.id) renderCompare(b); }).catch(() => {});
    api("/api/costs").then(renderCosts).catch(() => {});
    api(mq("/api/swing")).then((s) => { if (id === MK.id) renderSwing(s); }).catch(() => {});
    api(mq("/api/picks")).then((p) => { if (id === MK.id) renderPicks(p); }).catch(() => {});
    api(mq("/api/followup")).then((f) => { if (id === MK.id) { followup = f; renderFollowup(f); } }).catch(() => {});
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
    const d = JSON.parse(e.data); toast(d.title, d.body);
    if ("Notification" in window && Notification.permission === "granted") new Notification(d.title, { body: d.body });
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
  const p = await Notification.requestPermission(); toast("Notifications", p === "granted" ? "Desktop notifications enabled." : "Permission was not granted.");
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
