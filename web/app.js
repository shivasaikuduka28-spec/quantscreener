/* QuantScreener dashboard. Plain JS + TradingView lightweight-charts (Apache-2.0). */
"use strict";
const LC = window.LightweightCharts;
const IST = 19800; // lightweight-charts renders UTC; shift so the axis reads in IST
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
  return x.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }); };
const pct = (x, d = 2) => { x = num(x); return x === null ? "–" : `${x >= 0 ? "+" : ""}${x.toFixed(d)}%`; };
const pp = (x) => { x = num(x); return x === null ? "–" : `${Math.round(100 * x)}%`; };
const cls = (x) => (num(x) === null ? "muted" : x > 0 ? "up" : x < 0 ? "down" : "muted");
const inr = (x, d = 0) => { x = num(x); return x === null ? "–" : `${x < 0 ? "−" : ""}₹${fmt(Math.abs(x), d)}`; };
const when = (iso, withDate = true) => iso ? new Date(iso).toLocaleString("en-IN", { timeZone: "Asia/Kolkata",
  ...(withDate ? { day: "numeric", month: "short" } : {}), hour: "numeric", minute: "2-digit" }) : "–";
const istDate = (t) => new Date((t + IST) * 1000).toISOString().slice(0, 10);

async function api(path, opts) {
  const r = await fetch(path, opts);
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

/* ---------------- Nifty view ---------------- */
function tile(el, row) {
  if (!row) { el.innerHTML = ""; return; }
  el.innerHTML = `
    <div class="label">${esc(row.name)} · ${esc(row.date)}</div>
    <div class="value">${fmt(row.median, 0)} <span class="${cls(row.median_change_pct)}" style="font-size:14px">${pct(row.median_change_pct)}</span></div>
    <div class="meta">50%: ${fmt(row.low50, 0)}–${fmt(row.high50, 0)} · 90%: ${fmt(row.low90, 0)}–${fmt(row.high90, 0)}</div>
    <div class="prob"><span>P(up) ${pp(row.p_up)}</span><span class="meter" role="img" aria-label="Probability up ${pp(row.p_up)}"><span style="width:${100 * row.p_up}%"></span></span></div>`;
}

function renderNifty(fc, cues, flows, news) {
  ensureCharts();
  const spotCue = (cues || []).find((c) => c.symbol === "^NSEI");
  $("spot").textContent = fmt(fc.spot, 1);
  if (spotCue) { $("spot-delta").textContent = pct(spotCue.change_pct); $("spot-delta").className = `delta ${cls(spotCue.change_pct)}`; }
  $("spot-meta").textContent = `Last bar ${when(fc.last_bar)} IST`;
  const rows = fc.headline?.rows || [];
  ["h0", "h1", "h2"].forEach((id, i) => tile($(id), rows[i]));

  if (fc.intraday) {
    const cand = fc.intraday.history.map((b) => ({ time: b.t + IST, open: b.o, high: b.h, low: b.l, close: b.c }));
    const path = fc.intraday.path.map((p) => ({ ...p, t: p.t + IST }));
    setForecast(charts.intraday, cand, path, "t");
    fitOnce(charts.intraday, $("chart-intraday"));
  }
  if (fc.daily) {
    const cand = fc.daily.history.map((b) => ({ time: istDate(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
    const path = fc.daily.path.map((p) => ({ ...p, d: p.date }));
    setForecast(charts.daily, cand, path, "d");
    fitOnce(charts.daily, $("chart-daily"));
    const spot = fc.spot || fc.daily.base_close;
    $("tbl-path").innerHTML = `<thead><tr><th>Session</th><th>Median</th><th>Change</th><th>50% band</th><th>90% band</th><th>P(up)</th></tr></thead><tbody>` +
      fc.daily.path.map((p) => `<tr><td>${esc(p.date)}${p.label ? ` <span class="muted">(${esc(p.label)})</span>` : ""}</td><td>${fmt(p.q50, 0)}</td>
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
  $("flows").textContent = flows ? `FII net ${inr(flows.fii_net)} cr · DII net ${inr(flows.dii_net)} cr (${flows.date || "latest"})` : "FII/DII flows unavailable";
  if (news) {
    const s = news.sentiment;
    $("sent-sub").innerHTML = `Aggregate sentiment <b class="${cls(s.score)}">${s.score >= 0 ? "+" : ""}${s.score.toFixed(2)}</b> (−1 to +1, confidence ${pp(s.confidence)}, ${s.n} headlines). It nudges the 1-day median by up to 0.15σ.`;
    $("brief").textContent = news.brief ? `${news.brief.text}\n\n— ${news.brief.by}, ${when(news.brief.at, false)} IST` :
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
  $("opt-sub").textContent = `${o.vol_view}. Forecast median at expiry ${fmt(o.forecast_median, 0)}. Lot size ${o.lot_size}. ` +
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

/* ---------------- Screener ---------------- */
let screen = null, sortKey = "score", sortDir = -1;
const SIG = { "Strong buy candidate": "good", "Buy candidate": "good", "Hold / watch": "off", "Avoid": "crit" };
const sigTag = (s) => `<span class="tag"><span class="dot ${SIG[s] === "good" ? "good" : SIG[s] === "crit" ? "" : "off"}" style="${SIG[s] === "crit" ? "background:var(--critical)" : ""}"></span>${esc(s)}</span>`;
const COLS = [
  ["symbol", "Stock", "l"], ["sector", "Sector", "l"], ["price", "Price"], ["score", "Score"], ["signal", "Signal", "l"],
  ["score_value", "Value"], ["score_quality", "Quality"], ["score_momentum", "Momentum"], ["score_ml", "ML"],
  ["fair_value", "Fair value"], ["upside_pct", "Upside"], ["pe", "P/E"], ["pred_ret_10d", "10d forecast"], ["p_up_10d", "P(up) 10d"],
  ["entry_low", "Buy zone"], ["target_10d", "Target 10d"], ["stop_loss", "Stop"], ["reward_risk", "Reward/risk"],
];
function renderScreener(data) {
  if (data) {
    screen = data;
    const m = data.model?.["10"];
    $("scr-sub").innerHTML = `Score = value 30% · quality 20% · momentum 20% · ML forecast 30%, with the ML weight scaled by its validated skill ` +
      `(${m ? `cross-sectional IC ${fmt(m.val_ic, 3)}, edge used ${pp(m.shrink)}` : "not trained"}). Updated ${when(data.generated_at, false)} IST. Click a row for the full analysis.`;
    const fill = (sel, vals) => { const cur = sel.value; sel.innerHTML = sel.options[0].outerHTML + [...new Set(vals)].sort().map((v) => `<option>${esc(v)}</option>`).join(""); sel.value = cur; };
    fill($("scr-signal"), data.rows.map((r) => r.signal));
    fill($("scr-sector"), data.rows.map((r) => r.sector));
  }
  if (!screen) return;
  const q = $("scr-q").value.toLowerCase(), sig = $("scr-signal").value, sec = $("scr-sector").value;
  let rows = screen.rows.filter((r) => (!q || r.symbol.toLowerCase().includes(q) || String(r.name).toLowerCase().includes(q)) &&
    (!sig || r.signal === sig) && (!sec || r.sector === sec));
  rows = rows.sort((a, b) => { const x = a[sortKey], y = b[sortKey]; if (x === y) return 0; if (x === null || x === undefined) return 1; if (y === null || y === undefined) return -1; return (x > y ? 1 : -1) * sortDir; });
  $("tbl-screener").innerHTML = `<thead><tr>${COLS.map(([k, n, a]) => `<th class="sortable ${a || ""}" data-k="${k}">${n}${k === sortKey ? (sortDir < 0 ? " ↓" : " ↑") : ""}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((r) => `<tr tabindex="0" data-sym="${esc(r.symbol)}">
      <td><b>${esc(r.symbol)}</b><br><span class="muted" style="font-size:11px">${esc(String(r.name).slice(0, 28))}</span></td><td class="l">${esc(r.sector)}</td>
      <td>${fmt(r.price)}</td><td><b>${fmt(r.score, 1)}</b></td><td class="l">${sigTag(r.signal)}</td>
      <td>${fmt(r.score_value, 0)}</td><td>${fmt(r.score_quality, 0)}</td><td>${fmt(r.score_momentum, 0)}</td><td>${fmt(r.score_ml, 0)}</td>
      <td>${fmt(r.fair_value)}</td><td class="${cls(r.upside_pct)}">${pct(r.upside_pct, 1)}</td><td>${fmt(r.pe, 1)}</td>
      <td class="${cls(r.pred_ret_10d)}">${pct(100 * (r.pred_ret_10d ?? 0), 2)}</td><td>${pp(r.p_up_10d)}</td>
      <td>${fmt(r.entry_low)}–${fmt(r.entry_high)}</td><td>${fmt(r.target_10d)}</td><td>${fmt(r.stop_loss)}</td><td>${fmt(r.reward_risk, 2)}</td></tr>`).join("") + "</tbody>";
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
  try { d = await api(`/api/stock/${encodeURIComponent(sym)}`); } catch (e) { $("d-sub").textContent = `Failed to load: ${e.message}`; return; }
  if (d.error) { $("d-sub").textContent = d.error; return; }
  const f = d.fundamentals || {}, r = d.screen || {};
  $("d-title").textContent = `${sym} · ${f.longName || ""}`;
  $("d-sub").textContent = `${f.sector || r.sector || ""} ${f.industry ? "· " + f.industry : ""} · news sentiment ${d.news_sentiment.score.toFixed(2)} (${d.news_sentiment.n} items)`;
  const t = (label, value, meta = "") => `<div class="card tile"><div class="label">${label}</div><div class="value">${value}</div><div class="meta">${meta}</div></div>`;
  const fc10 = d.forecast?.["10"], fc15 = d.forecast?.["15"];
  $("d-tiles").innerHTML =
    t("Composite score", r.score !== undefined ? fmt(r.score, 1) : "–", r.signal ? sigTag(r.signal) : "") +
    t("Fair value", fmt(r.fair_value), `${pct(r.upside_pct, 1)} vs price ${fmt(r.price)}`) +
    t("10-session forecast", fc10 ? fmt(fc10.q50) : "–", fc10 ? `90%: ${fmt(fc10.q05)}–${fmt(fc10.q95)} · P(up) ${pp(fc10.p_up)}${fc10.shrink === 0 ? " · no proven edge" : ""}` : "") +
    t("Trade plan", r.entry_low ? `${fmt(r.entry_low)}–${fmt(r.entry_high)}` : "–", r.target_10d ? `Target ${fmt(r.target_10d)} · stop ${fmt(r.stop_loss)} · R/R ${fmt(r.reward_risk, 2)}` : "");
  if (!stockChart) { stockChart = makeChart($("chart-stock"), { timeVisible: false }); bindReadout(stockChart, $("ro-stock")); }
  const cand = d.history.map((b) => ({ time: istDate(b.t), open: b.o, high: b.h, low: b.l, close: b.c }));
  const lastDate = cand[cand.length - 1]?.time;
  const path = Object.entries(d.forecast || {}).map(([h, x]) => ({ ...x, d: addBusinessDays(lastDate, Number(h)) })).sort((a, b) => (a.d > b.d ? 1 : -1));
  setForecast(stockChart, cand, path, "d");
  stockChart.chart.timeScale().setVisibleLogicalRange({ from: cand.length - 130, to: cand.length + path.length + 3 });
  const F = [["Market cap", f.marketCap, (x) => "₹" + fmt(x / 1e7, 0) + " cr"], ["P/E (TTM)", f.trailingPE, (x) => fmt(x, 1)], ["Forward P/E", f.forwardPE, (x) => fmt(x, 1)],
    ["Price / book", f.priceToBook, (x) => fmt(x, 2)], ["EV / EBITDA", f.enterpriseToEbitda, (x) => fmt(x, 1)], ["ROE", f.returnOnEquity, pp], ["Net margin", f.profitMargins, pp],
    ["Operating margin", f.operatingMargins, pp], ["Debt / equity", f.debtToEquity, (x) => fmt(x, 0)], ["Revenue growth", f.revenueGrowth, pp], ["Earnings growth", f.earningsGrowth, pp],
    ["Dividend yield", f.dividendYield, (x) => fmt(x, 2) + "%"], ["Beta", f.beta, (x) => fmt(x, 2)], ["Analyst target", f.targetMeanPrice, (x) => fmt(x)],
    ["Analysts", f.numberOfAnalystOpinions, (x) => fmt(x, 0)], ["52-week range", f.fiftyTwoWeekLow, () => `${fmt(f.fiftyTwoWeekLow)}–${fmt(f.fiftyTwoWeekHigh)}`]];
  $("d-fund").innerHTML = F.filter(([, v]) => v !== undefined && v !== null).map(([n, v, g]) => `<div><span>${n}</span>${g(v)}</div>`).join("") +
    (d.summary ? `<div style="grid-column:1/-1"><span>Business</span>${esc(d.summary.slice(0, 600))}</div>` : "");
  if (d.report) $("d-report-body").innerHTML = md(d.report.text) + `<p class="muted">Written by ${esc(d.report.by)}, ${when(d.report.generated_at)} IST</p>`;
  $("d-news").innerHTML = newsList(d.news) || '<div class="empty">No recent headlines matched this stock.</div>';
}
function closeDrawer() { $("drawer").classList.remove("open"); $("drawer-bg").classList.remove("open"); }
$("d-close").onclick = closeDrawer; $("drawer-bg").onclick = closeDrawer;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
$("d-report").onclick = async () => {
  if (!currentSym) return;
  $("d-report-body").innerHTML = '<span class="muted">Writing report… this can take up to a minute with an LLM.</span>';
  try { const r = await api(`/api/stock/${encodeURIComponent(currentSym)}/report`, { method: "POST" });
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
  $("tbl-alerts").innerHTML = `<thead><tr><th>Time (IST)</th><th class="l">Type</th><th class="l">Alert</th><th class="l">Delivered</th></tr></thead><tbody>` +
    (a || []).map((x) => `<tr><td>${when(x.created)}</td><td class="l">${esc(x.kind)}</td>
      <td class="l" style="white-space:normal"><b>${esc(x.title)}</b><br><span class="muted">${esc(x.body)}</span></td><td class="l">${esc(x.delivered)}</td></tr>`).join("") + "</tbody>";
}
let sbtChart = null;
function renderBacktests(bt, track) {
  const res = bt?.nifty?.results;
  if (res) {
    const rows = Object.entries(res).filter(([, v]) => !v.error);
    $("tbl-bt").innerHTML = `<thead><tr><th>Test</th><th>Predictions</th><th>Hit rate</th><th>Hit rate when confident</th><th>Confident share</th>
      <th>90% band coverage</th><th>Brier skill</th><th>IC</th><th>Strategy return</th><th>Buy &amp; hold</th><th>Strategy Sharpe</th><th>Max drawdown</th><th class="l">Period</th></tr></thead><tbody>` +
      rows.map(([k, v]) => `<tr><td>${esc(k)}</td><td>${fmt(v.n_predictions, 0)}</td><td>${pp(v.direction_hit_rate)}</td><td>${pp(v.confident_hit_rate)}</td>
        <td>${pp(v.confident_share)}</td><td>${pp(v.band90_coverage)}</td><td>${fmt(v.brier_skill, 3)}</td><td>${fmt(v.information_coefficient, 3)}</td>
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
  }
  const tr = Object.entries(track || {});
  $("tbl-track").innerHTML = tr.length ? `<thead><tr><th>Horizon</th><th>Scored forecasts</th><th>Direction hit rate</th><th>Inside 50% band</th><th>Inside 90% band</th><th>Mean abs. error</th></tr></thead><tbody>` +
    tr.map(([h, g]) => `<tr><td>${esc(h)}</td><td>${g.n}</td><td>${pp(g.direction_hit_rate)}</td><td>${pp(g.band50_coverage)}</td><td>${pp(g.band90_coverage)}</td><td>${fmt(g.mean_abs_error_pct, 2)}%</td></tr>`).join("") + "</tbody>"
    : '<tbody><tr><td class="empty">No forecasts have matured yet. Leave the app running.</td></tr></tbody>';
}

/* ---------------- status, loading, live updates ---------------- */
function renderStatus(st) {
  const open = st.market_open;
  $("mkt-dot").className = `dot ${st.status === "ok" ? (open ? "good" : "off") : "warn"}`;
  $("mkt-label").textContent = st.status === "ok" ? (open ? "Market open" : "Market closed") : st.status === "refreshing" ? "Refreshing…" : "Warming up models…";
  $("src-label").textContent = st.data_mode ? `Data: ${st.data_mode}${st.llm?.grok ? " · Grok on" : ""}${st.llm?.claude ? " · Claude on" : ""}` : "";
  $("upd-label").textContent = st.updated_at ? `Updated ${when(st.updated_at, false)} IST` + (st.next_refresh ? ` · next ${when(st.next_refresh, false)}` : "") : "";
  if (st.disclaimer) $("disclaimer").textContent = st.disclaimer;
}

let loading = false;
async function loadAll() {
  if (loading) return; loading = true;
  document.querySelector("main").classList.add("stale"); // hold the previous render, no skeleton flash
  try {
    const st = await api("/api/status"); renderStatus(st);
    if (st.status !== "ok" && !st.updated_at) { setTimeout(() => { loading = false; loadAll(); }, 4000); return; }
    const [fc, opt, mkt, news, alerts, bt, track] = await Promise.all([
      api("/api/nifty/forecast"), api("/api/options"), api("/api/market"), api("/api/news"), api("/api/alerts"),
      api("/api/backtests"), api("/api/track-record")]);
    renderNifty(fc, mkt.cues, mkt.flows, news); renderOptions(opt); renderNews(news); renderAlerts(alerts, st.channels); renderBacktests(bt, track);
    try { renderScreener(await api("/api/screener")); } catch (e) { $("scr-sub").textContent = "Screener is still computing…"; }
  } catch (e) {
    console.error(e);
  } finally {
    document.querySelector("main").classList.remove("stale");
    loading = false;
  }
}

function toast(title, body) {
  const el = document.createElement("div"); el.className = "toast";
  el.innerHTML = `<b>${esc(title)}</b>${esc(body)}`; $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 15000);
}
function connectStream() {
  const es = new EventSource("/api/stream");
  es.addEventListener("update", () => loadAll());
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
$("btn-refresh").onclick = async () => { $("btn-refresh").disabled = true; try { await api("/api/refresh", { method: "POST" }); await loadAll(); } finally { $("btn-refresh").disabled = false; } };
$("btn-test").onclick = async () => { const r = await api("/api/alerts/test", { method: "POST" }); toast("Test alert sent", `Delivered via: ${r.delivered.join(", ")}`); };
$("btn-notify").onclick = async () => {
  if (!("Notification" in window)) { toast("Notifications unavailable", "This browser does not support desktop notifications."); return; }
  const p = await Notification.requestPermission(); toast("Notifications", p === "granted" ? "Desktop notifications enabled." : "Permission was not granted.");
};
loadAll(); connectStream();
setInterval(loadAll, 120000); // fallback in case the event stream drops
