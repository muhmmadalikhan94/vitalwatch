// VitalWatch central station - vanilla JS, no build step.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const SEV_RANK = { high: 3, medium: 2, low: 1 };
const COLORS = { hr: "#ff5c8f", spo2: "#8fdcff", rr: "#8b93ff", sbp: "#c9b6ff", dbp: "#9a86e8", temp: "#ffab7d", risk: "#b58cff" };
const HISTORY = 36; // bars in the metric cards

// mirrors processing/detectors.py LIMITS (alarm, severe) - used only for colouring numbers
const LIMITS = {
  hr: { hi: [130, 150], lo: [45, 38] },
  spo2: { lo: [90, 85] },
  rr: { hi: [25, 30], lo: [8, 6] },
  sbp: { hi: [185, 200], lo: [90, 80] },
  temp: { hi: [38.4, 39.2], lo: [35.0, 34.0] },
};
const NORMAL = { hr: [51, 90], spo2: [96, 100], rr: [12, 20], sbp: [111, 219], temp: [36.1, 38.0] };
const BANDS = [
  ["low", "Low", "0-4", "low"],
  ["lowmed", "Low-medium", "a single 3", "low-medium"],
  ["medium", "Medium", "5-6", "medium"],
  ["high", "High", "7+", "high"],
];

const state = {
  keys: [],
  patients: new Map(),
  tiles: new Map(),
  episodes: new Map(),
  byPatient: new Map(),
  feed: [],
  stats: {},
  hist: { rate: [], alerts: [], lat: [], unack: [] },
  sort: "bed",
  onlyAlerting: false,
  feedMode: "active",
  drawerPid: null,
  drawerMin: 60,
  ackTarget: null,
  order: "",
  evalLoaded: false,
};

// ----------------------------------------------------------------- helpers

const idx = (k) => state.keys.indexOf(k);
const fmt = (v, d = 0) => (v == null || Number.isNaN(v) ? "–" : Number(v).toFixed(d));
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1).replaceAll("_", " ") : "");

function flag(sig, v, scale2) {
  if (v == null) return "";
  const L = LIMITS[sig];
  if (!L) return "";
  const lo = sig === "spo2" && scale2 ? [85, 80] : L.lo;
  if ((L.hi && v > L.hi[1]) || (lo && v < lo[1])) return "crit";
  if ((L.hi && v > L.hi[0]) || (lo && v < lo[0])) return "warn";
  return "";
}

function fmtClock(ts) {
  if (!ts) return "--:--:--";
  return new Date(ts * 1000).toLocaleTimeString([], { hour12: false });
}

function ago(ts) {
  const now = state.stats.sim_now;
  if (!ts || !now) return "";
  const s = Math.max(0, now - ts);
  if (s < 10) return "just now";
  if (s < 90) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  const h = Math.floor(s / 3600);
  return `${h} h ${Math.round((s - h * 3600) / 60)} min ago`;
}

function store(key, value) {
  try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { return null; }
}

function setRing(el, value, max, band) {
  el.style.setProperty("--p", Math.max(0.02, Math.min(1, (value || 0) / max)));
  el.className = el.className.replace(/\bb-[\w-]+/g, "").trim() + (band ? ` b-${band}` : "");
}

// ------------------------------------------------------------------- tiles

function makeTile(pid) {
  const el = document.createElement("article");
  el.className = "tile";
  el.tabIndex = 0;
  el.dataset.pid = pid;
  el.innerHTML = `
    <div class="t-head">
      <span class="t-bed"></span>
      <div class="t-who"><div class="t-pid"></div><div class="t-sub"></div></div>
      <div class="ring" title="NEWS2 on 60 s window medians" style="--p:0"><span>–</span></div>
    </div>
    <div class="vitals">
      <div class="v hr"><label>Heart rate</label><b>–</b><small>bpm</small></div>
      <div class="v spo2"><label>SpO₂</label><b>–</b><small>%</small></div>
      <div class="v bp"><label>Blood pressure</label><b>–</b></div>
      <div class="v rr small"><label>Resp.</label><b>–</b><small>/min</small></div>
      <div class="v temp small"><label>Temp</label><b>–</b><small>°C</small></div>
      <div class="v map small"><label>MAP</label><b>–</b><small>mmHg</small></div>
    </div>
    <canvas class="spark" aria-hidden="true"></canvas>
    <div class="t-foot"><span>model risk</span><div class="riskbar"><i></i></div><span class="risk-num">–</span></div>
    <div class="t-alert"></div>`;
  const refs = {
    bed: $(".t-bed", el), pid: $(".t-pid", el), sub: $(".t-sub", el), ring: $(".ring", el), ringV: $(".ring span", el),
    hr: $(".v.hr", el), spo2: $(".v.spo2", el), bp: $(".v.bp", el), rr: $(".v.rr", el), temp: $(".v.temp", el), map: $(".v.map", el),
    spark: $(".spark", el), risk: $(".riskbar", el), riskI: $(".riskbar i", el), riskNum: $(".risk-num", el), alert: $(".t-alert", el),
  };
  el.addEventListener("click", () => openDrawer(pid));
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDrawer(pid); } });
  state.tiles.set(pid, { el, refs });
  return el;
}

function setVital(cell, value, digits, cls) {
  $("b", cell).textContent = fmt(value, digits);
  cell.classList.toggle("warn", cls === "warn");
  cell.classList.toggle("crit", cls === "crit");
  cell.classList.toggle("na", value == null);
}

const activeFor = (pid) => (state.byPatient.get(pid) || []).filter((e) => e.status === "active");

function topEpisode(pid) {
  const eps = activeFor(pid);
  eps.sort((a, b) => (SEV_RANK[b.severity_name] || 0) - (SEV_RANK[a.severity_name] || 0) || b.last_ts - a.last_ts);
  return eps[0];
}

function updateTile(pid) {
  const p = state.patients.get(pid);
  if (!p) return;
  let t = state.tiles.get(pid);
  if (!t) { $("#grid").appendChild(makeTile(pid)); t = state.tiles.get(pid); state.order = ""; }
  const { el, refs } = t;
  const m = p.meta || {};
  const L = p.latest || {};
  const scale2 = (L.spo2_scale || m.spo2_scale) === 2;

  refs.bed.textContent = (m.bed || L.bed || "–").replace(/^B/, "");
  refs.pid.textContent = pid;
  const tags = [];
  if (L.on_oxygen ?? m.on_oxygen) tags.push('<span class="tag">O₂</span>');
  if (scale2) tags.push('<span class="tag" title="SpO2 target 88-92%">scale 2</span>');
  if (L.consciousness && L.consciousness !== "A") tags.push('<span class="tag warn">new confusion</span>');
  refs.sub.innerHTML = `${esc(cap(m.condition || ""))}${m.age_band ? " · " + esc(m.age_band) : ""} ${tags.join("")}`;

  setVital(refs.hr, L.hr, 0, flag("hr", L.hr));
  setVital(refs.spo2, L.spo2, 0, flag("spo2", L.spo2, scale2));
  const bpb = $("b", refs.bp);
  if (L.sbp == null) bpb.textContent = "–";
  else bpb.innerHTML = `${fmt(L.sbp)}<span>/${fmt(L.dbp)}</span>`;
  const bpFlag = flag("sbp", L.sbp);
  refs.bp.classList.toggle("warn", bpFlag === "warn");
  refs.bp.classList.toggle("crit", bpFlag === "crit");
  refs.bp.classList.toggle("na", L.sbp == null);
  setVital(refs.rr, L.rr, 0, flag("rr", L.rr));
  setVital(refs.temp, L.temp, 1, flag("temp", L.temp));
  const map = L.sbp != null && L.dbp != null ? (L.sbp + 2 * L.dbp) / 3 : null;
  setVital(refs.map, map, 0, map != null && map < 65 ? "crit" : "");

  refs.ringV.textContent = L.news2 ?? "–";
  setRing(refs.ring, L.news2, 12, L.news2_band || "low");
  const risk = L.risk;
  refs.riskI.style.width = risk == null ? "0" : `${Math.round(risk * 100)}%`;
  refs.risk.classList.toggle("hot", risk != null && risk >= 0.5);
  refs.riskNum.textContent = risk == null ? "n/a" : risk.toFixed(2);

  const ep = topEpisode(pid);
  el.classList.remove("sev-high", "sev-medium", "sev-low", "unack");
  let accent = null;
  if (ep) {
    const sev = ep.severity_name || "low";
    accent = sev;
    el.classList.add(`sev-${sev}`);
    if (!ep.acknowledged) el.classList.add("unack");
    const n = activeFor(pid).length;
    refs.alert.className = `t-alert on ${sev}`;
    refs.alert.innerHTML = `<span>⚠ <b>${esc(cap(ep.category))}</b>${n > 1 ? ` +${n - 1}` : ""} · ${esc(sev)} · ${esc(ago(ep.raised_ts))}</span>` +
      (ep.acknowledged ? `<span class="ack">✓ ${esc(ep.acknowledged.by)}</span>` : "");
  } else {
    refs.alert.className = "t-alert";
    refs.alert.textContent = "";
  }
  el.classList.toggle("stale", !!(L.ts && state.stats.sim_now && state.stats.sim_now - L.ts > 120));
  drawSpark(refs.spark, p.trend, accent);
}

// HR as glowing gradient bars (like the metric cards), SpO2 as a thin line on top
function drawSpark(canvas, trend, accent) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w) return;
  if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!trend || trend.length < 2) return;

  const nBars = Math.max(12, Math.floor(w / 6));
  const k = idx("hr");
  const step = trend.length / nBars;
  const vals = [];
  for (let i = 0; i < nBars; i++) {
    const seg = trend.slice(Math.floor(i * step), Math.max(Math.floor((i + 1) * step), Math.floor(i * step) + 1)).map((r) => r[k]).filter((v) => v != null);
    vals.push(seg.length ? seg.reduce((a, b) => a + b, 0) / seg.length : null);
  }
  const present = vals.filter((v) => v != null);
  if (present.length) {
    let lo = Math.min(...present), hi = Math.max(...present);
    if (hi - lo < 30) { const c = (hi + lo) / 2; lo = c - 15; hi = c + 15; }
    const top = accent === "high" ? "#ff4d6d" : accent === "medium" ? "#ff9f6e" : accent === "low" ? "#ffd36b" : "#8fdcff";
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, top);
    grad.addColorStop(1, "rgba(123,108,255,0.08)");
    ctx.fillStyle = grad;
    ctx.shadowColor = top;
    ctx.shadowBlur = 6;
    const bw = w / nBars;
    vals.forEach((v, i) => {
      if (v == null) return;
      const bh = 4 + ((v - lo) / (hi - lo)) * (h - 10);
      const x = i * bw + 1;
      const r = Math.min(2, (bw - 2) / 2);
      ctx.beginPath();
      ctx.roundRect ? ctx.roundRect(x, h - bh, bw - 2, bh, [r, r, 0, 0]) : ctx.rect(x, h - bh, bw - 2, bh);
      ctx.fill();
    });
    ctx.shadowBlur = 0;
  }
  const ks = idx("spo2");
  const sv = trend.map((r) => r[ks]).filter((v) => v != null);
  if (sv.length > 1) {
    let lo = Math.min(...sv), hi = Math.max(...sv);
    if (hi - lo < 8) { const c = (hi + lo) / 2; lo = c - 4; hi = c + 4; }
    ctx.beginPath();
    let pen = false;
    trend.forEach((r, i) => {
      const v = r[ks];
      if (v == null) { pen = false; return; }
      const x = (i / (trend.length - 1)) * w;
      const y = 3 + (1 - (v - lo) / (hi - lo)) * (h * 0.55);
      if (pen) ctx.lineTo(x, y); else { ctx.moveTo(x, y); pen = true; }
    });
    ctx.strokeStyle = "rgba(255,255,255,0.55)";
    ctx.lineWidth = 1.2;
    ctx.stroke();
  }
}

function acuity(pid) {
  const p = state.patients.get(pid);
  const ep = topEpisode(pid);
  return (ep ? (SEV_RANK[ep.severity_name] || 0) * 100 : 0) + (p?.latest?.news2 || 0) * 5 + (p?.latest?.risk || 0) * 10;
}

function arrangeGrid() {
  const pids = [...state.patients.keys()];
  if (state.sort === "acuity") pids.sort((a, b) => acuity(b) - acuity(a));
  else pids.sort((a, b) => (state.patients.get(a).meta?.bed || a).localeCompare(state.patients.get(b).meta?.bed || b));
  const visible = pids.filter((pid) => !state.onlyAlerting || activeFor(pid).length);
  const key = visible.join(",");
  if (key === state.order) return;
  state.order = key;
  const grid = $("#grid");
  for (const pid of pids) state.tiles.get(pid)?.el.classList.toggle("hidden", !visible.includes(pid));
  for (const pid of visible) { const t = state.tiles.get(pid); if (t) grid.appendChild(t.el); }
  if (!visible.length && state.onlyAlerting) {
    if (!$("#grid-empty")) grid.insertAdjacentHTML("beforeend", '<div id="grid-empty" class="empty card"><b>No active alerts</b>Every patient is within their expected range.</div>');
  } else $("#grid-empty")?.remove();
}

// -------------------------------------------------------------- side panel

function renderPulse() {
  const s = state.stats;
  const latest = [...state.patients.values()].map((p) => p.latest).filter(Boolean);
  const attention = new Set([...state.episodes.values()].filter((e) => e.status === "active").map((e) => e.patient_id));
  const bs = s.active_by_severity || {};
  const orb = $("#orb");
  orb.className = "orb" + (bs.high ? " high" : bs.medium || bs.low ? " medium" : "");
  $("#orb-text").textContent = attention.size
    ? `${attention.size} patient${attention.size > 1 ? "s" : ""} need${attention.size > 1 ? "" : "s"} attention`
    : "All patients stable";
  $("#pulse-sub").textContent = `${(s.readings || 0).toLocaleString()} readings`;
  $("#m-beds").textContent = s.patients ?? "–";
  const news = latest.map((l) => l.news2).filter((v) => v != null).sort((a, b) => a - b);
  $("#m-news").textContent = news.length ? news[Math.floor(news.length / 2)] : "–";
  $("#m-rate").textContent = fmt(s.readings_per_s, 0);

  const counts = { low: 0, "low-medium": 0, medium: 0, high: 0 };
  for (const l of latest) counts[l.news2_band || "low"] = (counts[l.news2_band || "low"] || 0) + 1;
  const total = latest.length || 1;
  $("#bands").innerHTML = BANDS.map(([cls, label, range, key]) => {
    const n = counts[key] || 0;
    const pct = Math.round((100 * n) / total);
    return `<div class="band ${cls}"><label>${label}<small>NEWS2 ${range}</small></label><div class="track"><i style="width:${Math.max(pct, n ? 3 : 0)}%"></i></div><b>${n}</b></div>`;
  }).join("");
}

function pushHist(key, v) {
  const h = state.hist[key];
  h.push(v ?? 0);
  if (h.length > HISTORY) h.shift();
}

function renderBars(id, values) {
  const el = $(id);
  const vals = values.length ? values : [0];
  const max = Math.max(...vals, 1e-9);
  const pad = Array(Math.max(0, HISTORY - vals.length)).fill(0).concat(vals);
  if (el.children.length !== HISTORY) el.innerHTML = "<i></i>".repeat(HISTORY);
  [...el.children].forEach((bar, i) => { bar.style.height = `${Math.max(4, (pad[i] / max) * 100)}%`; });
}

function renderKpis() {
  const s = state.stats;
  $("#k-patients").textContent = s.patients ?? "–";
  $("#k-readings").textContent = `${fmt(s.readings_per_s, 0)} readings / s`;
  $("#k-active").textContent = s.active_alerts ?? "–";
  const bs = s.active_by_severity || {};
  $("#k-sev").innerHTML = ["high", "medium", "low"].filter((k) => bs[k]).map((k) => `<span class="${k}">${bs[k]} ${k}</span>`).join("") || "none";
  $("#k-unack").textContent = s.unacknowledged ?? "–";
  const p50 = s.latency_alert_p50_ms ?? s.latency_reading_p50_ms;
  const p95 = s.latency_alert_p95_ms ?? s.latency_reading_p95_ms;
  $("#k-lat").textContent = p50 == null ? "–" : `${fmt(p50)} ms`;
  $("#k-lat2").textContent = p95 == null ? "gateway → screen" : `p95 ${fmt(p95)} ms`;

  if (s.suppressed_pct != null) {
    $("#score-val").textContent = `${Math.round(s.suppressed_pct)}%`;
    $("#score-ring").style.setProperty("--p", Math.max(0.02, s.suppressed_pct / 100));
    $("#score-label").textContent = `${s.alerts_raised} raised vs ${s.naive_alarms} bedside`;
  }
  $("#clock").textContent = fmtClock(s.sim_now);
  const up = s.uptime_s || 0;
  $("#uptime").textContent = up < 3600 ? `${Math.floor(up / 60)} min` : `${Math.floor(up / 3600)} h ${Math.floor((up % 3600) / 60)} min`;
  if (s.sim_now) {
    const d = new Date(s.sim_now * 1000);
    const h = d.getHours();
    $("#greeting").textContent = `Good ${h < 12 ? "morning" : h < 18 ? "afternoon" : "evening"}, central station`;
    $("#today").textContent = `here's the ward overview for ${d.toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" })}`;
  }
  renderBars("#b-rate", state.hist.rate);
  renderBars("#b-alerts", state.hist.alerts);
  renderBars("#b-lat", state.hist.lat);
  renderBars("#b-naive", state.hist.unack);
}

// -------------------------------------------------------------------- feed

function indexEpisodes() {
  state.byPatient = new Map();
  for (const e of state.episodes.values()) {
    if (!state.byPatient.has(e.patient_id)) state.byPatient.set(e.patient_id, []);
    state.byPatient.get(e.patient_id).push(e);
  }
}

function alertCard(e, opts = {}) {
  const sev = e.status === "resolved" && !opts.transition ? "resolved" : e.severity_name || "low";
  const reasons = (e.reasons || []).slice(0, 3).map((r) => `<li>${esc(r)}</li>`).join("");
  const ack = e.acknowledged
    ? `<span class="acked">✓ ${esc(e.acknowledged.by)}</span>`
    : e.status === "active" && e.episode_id ? `<button class="btn-ack" data-ack="${esc(e.episode_id)}">Acknowledge</button>` : "";
  const status = opts.transition
    ? `<span class="sevtag ${e.status === "resolved" ? "resolved" : esc(e.severity_name)}">${esc(e.status)}</span>`
    : `<span class="sevtag ${esc(sev)}">${esc(sev)}</span>`;
  const when = opts.transition ? e.ts : e.raised_ts ?? e.ts;
  return `<div class="alert-card ${esc(sev)} ${opts.fresh ? "fresh" : ""}" data-pid="${esc(e.patient_id)}">
    <div class="ac-top"><span class="bed">${esc(e.bed)}</span><b>${esc(cap(e.category))}</b>${status}<time>${esc(ago(when))}</time></div>
    ${reasons ? `<ul class="ac-reasons">${reasons}</ul>` : ""}
    <div class="ac-meta"><span>${esc(e.detector || "")}${e.news2 != null ? ` · NEWS2 ${e.news2}` : ""}</span>${ack}</div>
  </div>`;
}

function renderFeed(freshId) {
  let html = "";
  if (state.feedMode === "active") {
    const eps = [...state.episodes.values()].filter((e) => e.status === "active");
    eps.sort((a, b) => (!!a.acknowledged - !!b.acknowledged) || (SEV_RANK[b.severity_name] || 0) - (SEV_RANK[a.severity_name] || 0) || b.last_ts - a.last_ts);
    html = eps.map((e) => alertCard(e, { fresh: e.episode_id === freshId })).join("");
    if (!eps.length) html = '<div class="empty"><b>All quiet</b>No active alerts on the ward.</div>';
  } else {
    html = state.feed.slice(0, 120).map((a) => alertCard({ ...a, acknowledged: state.episodes.get(a.episode_id)?.acknowledged }, { transition: true })).join("");
    if (!html) html = '<div class="empty">No alerts yet.</div>';
  }
  $("#feed-list").innerHTML = html;
}

// -------------------------------------------------------------- websocket

let retry = 1000;
function connect() {
  const conn = $("#conn");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { conn.className = "conn live"; conn.title = "live"; retry = 1000; };
  ws.onclose = () => {
    conn.className = "conn down"; conn.title = "reconnecting";
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 10000);
  };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
}

function renderAll() {
  for (const pid of state.patients.keys()) updateTile(pid);
  arrangeGrid();
  renderFeed();
  renderKpis();
  renderPulse();
}

function handle(msg) {
  if (msg.type === "snapshot") {
    state.keys = msg.trend_keys;
    state.stats = msg.stats;
    state.patients = new Map(Object.entries(msg.patients));
    state.episodes = new Map(msg.episodes.map((e) => [e.episode_id, e]));
    state.feed = msg.feed;
    state.hist = { rate: [], alerts: [], lat: [], unack: [] };
    for (const h of msg.history || []) {
      pushHist("rate", h.readings_per_s);
      pushHist("alerts", h.active_alerts);
      pushHist("lat", h.latency_reading_p50_ms);
      pushHist("unack", h.unacknowledged);
    }
    indexEpisodes();
    $("#grid").innerHTML = "";
    state.tiles.clear();
    state.order = "";
    renderAll();
    applyHash();
  } else if (msg.type === "tick") {
    state.stats = msg.stats;
    pushHist("rate", msg.stats.readings_per_s);
    pushHist("alerts", msg.stats.active_alerts);
    pushHist("lat", msg.stats.latency_reading_p50_ms);
    pushHist("unack", msg.stats.unacknowledged);
    for (const [pid, upd] of Object.entries(msg.updates)) {
      const p = state.patients.get(pid) || { meta: upd.meta, latest: null, trend: [] };
      p.meta = upd.meta || p.meta;
      if (upd.latest) {
        p.latest = upd.latest;
        const last = p.trend[p.trend.length - 1];
        for (const row of upd.trend) if (!last || row[0] > last[0]) p.trend.push(row);
        if (p.trend.length > 180) p.trend.splice(0, p.trend.length - 180);
      }
      state.patients.set(pid, p);
    }
    renderAll();
  } else if (msg.type === "alert") {
    const a = msg.alert;
    state.episodes.set(msg.episode.episode_id, msg.episode);
    state.feed.unshift(a);
    if (state.feed.length > 300) state.feed.length = 300;
    indexEpisodes();
    updateTile(a.patient_id);
    renderFeed(a.status === "raised" ? a.episode_id : null);
    renderPulse();
    if (a.status === "raised" && a.severity_name === "high") toast(`${a.bed} · ${cap(a.category)}`, (a.reasons || [])[0] || "", "high");
    if (state.drawerPid === a.patient_id) loadDrawer();
  } else if (msg.type === "ack") {
    state.episodes.set(msg.episode.episode_id, msg.episode);
    indexEpisodes();
    updateTile(msg.episode.patient_id);
    renderFeed();
  }
}

// ------------------------------------------------------------------ toasts

function toast(title, body, sev = "high") {
  const el = document.createElement("div");
  el.className = "toast";
  el.style.setProperty("--tc", sev === "high" ? "var(--high)" : sev === "ok" ? "var(--ok)" : "var(--medium)");
  el.innerHTML = `<b>${esc(title)}</b><small>${esc(body)}</small>`;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), 6000);
}

// ------------------------------------------------------------- ack dialog

function openAck(eid) {
  const e = state.episodes.get(eid);
  if (!e) return;
  state.ackTarget = eid;
  $("#ack-what").textContent = `${e.bed} · ${cap(e.category)} (${e.severity_name}) · raised ${ago(e.raised_ts)}`;
  const f = $("#ack-form");
  f.by.value = store("vw-staff") || "";
  f.note.value = "";
  $("#ack-dialog").classList.remove("hidden");
  (f.by.value ? f.note : f.by).focus();
}

async function submitAck(ev) {
  ev.preventDefault();
  const f = ev.target;
  const by = f.by.value.trim();
  if (!by) return;
  store("vw-staff", by);
  const r = await fetch(`/api/episodes/${encodeURIComponent(state.ackTarget)}/ack`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ by, note: f.note.value.trim() }),
  });
  $("#ack-dialog").classList.add("hidden");
  if (r.ok) {
    const ep = await r.json();
    state.episodes.set(ep.episode_id, { ...state.episodes.get(ep.episode_id), ...ep });
    indexEpisodes();
    updateTile(ep.patient_id);
    renderFeed();
    toast("Acknowledged", `${ep.bed} · ${cap(ep.category)} by ${by}`, "ok");
    if (state.drawerPid) loadDrawer();
  } else toast("Could not acknowledge", `server said ${r.status}`, "medium");
}

// ------------------------------------------------------------------ drawer

function openDrawer(pid) {
  state.drawerPid = pid;
  $("#drawer").classList.remove("hidden");
  $("#drawer").setAttribute("aria-hidden", "false");
  loadDrawer();
}

function closeDrawer() {
  state.drawerPid = null;
  $("#drawer").classList.add("hidden");
  $("#drawer").setAttribute("aria-hidden", "true");
}

async function loadDrawer() {
  const pid = state.drawerPid;
  if (!pid) return;
  const r = await fetch(`/api/patients/${encodeURIComponent(pid)}/history?minutes=${state.drawerMin}`);
  if (!r.ok || state.drawerPid !== pid) return;
  const data = await r.json();
  const p = state.patients.get(pid) || {};
  const m = p.meta || data.patient || {};
  const L = p.latest || {};
  const scale2 = m.spo2_scale === 2;
  $("#d-title").textContent = `Bed ${m.bed || "?"} · ${pid}`;
  $("#d-sub").textContent = [cap(m.condition || ""), m.age_band && `age ${m.age_band}`, m.on_oxygen && "on supplemental O₂",
    scale2 && "SpO₂ scale 2 (target 88–92%)", L.risk != null && `model risk ${L.risk.toFixed(2)}`].filter(Boolean).join(" · ");

  $("#d-news").textContent = L.news2 ?? "–";
  setRing($("#d-ring"), L.news2, 12, L.news2_band || "low");
  $("#d-band").textContent = `${cap((L.news2_band || "low").replace("-", " "))} clinical risk`;

  const base = m.baseline || {};
  const rows = [["hr", "Heart rate", "bpm", 0], ["spo2", "SpO₂", "%", 0], ["rr", "Resp. rate", "/min", 0],
    ["sbp", "Systolic BP", "mmHg", 0], ["dbp", "Diastolic BP", "mmHg", 0], ["temp", "Temperature", "°C", 1]];
  $("#d-now").innerHTML = rows.map(([k, label, unit, d]) => {
    const cls = flag(k, L[k], scale2);
    return `<div class="row ${cls}"><span class="dot" style="background:${COLORS[k]};box-shadow:0 0 8px ${COLORS[k]}"></span>
      <label>${label}</label><b>${fmt(L[k], d)}<small>${unit}</small></b><span class="pill">usual ${fmt(base[k], d)}</span></div>`;
  }).join("");

  const spans = new Map();
  for (const a of data.alerts) {
    const s = spans.get(a.episode_id) || { start: a.onset_ts, end: null, sev: a.severity_name, cat: a.category };
    if (a.status === "resolved") s.end = a.ts;
    else s.sev = a.severity_name;
    spans.set(a.episode_id, s);
  }
  const spanList = [...spans.values()].map((s) => ({ ...s, end: s.end ?? data.now }));

  const charts = [
    { keys: ["hr"], title: "Heart rate", unit: "bpm", normal: NORMAL.hr },
    { keys: ["spo2"], title: "SpO₂", unit: "%", normal: scale2 ? [88, 92] : NORMAL.spo2 },
    { keys: ["rr"], title: "Respiratory rate", unit: "/min", normal: NORMAL.rr },
    { keys: ["sbp", "dbp"], title: "Blood pressure", unit: "mmHg", normal: null },
    { keys: ["temp"], title: "Temperature", unit: "°C", normal: NORMAL.temp, digits: 1 },
  ];
  $("#d-charts").innerHTML = charts.map((c) => chart(c, data.points, data.since, data.now, spanList)).join("");

  const eps = [...state.episodes.values()].filter((e) => e.patient_id === pid).sort((a, b) => b.last_ts - a.last_ts);
  $("#d-alerts").innerHTML = eps.length ? eps.map((e) => alertCard(e)).join("") : '<div class="empty card">No alerts for this patient in this session.</div>';
}

function chart(c, points, since, now, spans) {
  const W = 840, H = 112, ml = 34, mr = 6, mt = 8, mb = 16;
  const xs = (t) => ml + ((t - since) / Math.max(now - since, 1)) * (W - ml - mr);
  const vals = points.flatMap((p) => c.keys.map((k) => p[k])).filter((v) => v != null);
  const last = points.length ? points[points.length - 1] : {};
  const lastTxt = c.keys.map((k) => fmt(last[k], c.digits || 0)).join("/");
  if (vals.length < 2) {
    return `<div class="chart"><div class="chart-head"><b>${c.title}</b><span>no data yet</span></div><svg viewBox="0 0 ${W} ${H}"></svg></div>`;
  }
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (c.normal) { lo = Math.min(lo, c.normal[0]); hi = Math.max(hi, c.normal[1]); }
  const pad = (hi - lo) * 0.1 || 1;
  lo -= pad; hi += pad;
  const ys = (v) => mt + (1 - (v - lo) / (hi - lo)) * (H - mt - mb);
  let defs = "", svg = "";
  for (let i = 0; i <= 3; i++) {
    const v = lo + ((hi - lo) * i) / 3;
    svg += `<line class="grid-line" x1="${ml}" x2="${W - mr}" y1="${ys(v)}" y2="${ys(v)}"/><text class="axis" x="${ml - 5}" y="${ys(v) + 3}" text-anchor="end">${fmt(v, c.digits || 0)}</text>`;
  }
  if (c.normal) svg += `<rect class="band" x="${ml}" width="${W - ml - mr}" y="${ys(c.normal[1])}" height="${ys(c.normal[0]) - ys(c.normal[1])}"/>`;
  for (const s of spans) {
    const x0 = Math.max(ml, xs(s.start)), x1 = Math.min(W - mr, xs(s.end));
    if (x1 > x0) svg += `<rect class="alert-span ${s.sev}" x="${x0}" width="${x1 - x0}" y="${mt}" height="${H - mt - mb}"><title>${esc(cap(s.cat))}</title></rect><line class="alert-mark" x1="${x0}" x2="${x0}" y1="${mt}" y2="${H - mb}"/>`;
  }
  c.keys.forEach((k, j) => {
    const gid = `g-${k}`;
    defs += `<linearGradient id="${gid}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="${COLORS[k]}" stop-opacity="${j ? 0.12 : 0.35}"/><stop offset="1" stop-color="${COLORS[k]}" stop-opacity="0"/></linearGradient>`;
    const segs = [];
    let cur = [];
    for (const p of points) {
      if (p[k] == null) { if (cur.length) segs.push(cur); cur = []; continue; }
      cur.push([xs(p.ts), ys(p[k])]);
    }
    if (cur.length) segs.push(cur);
    for (const seg of segs) {
      const line = seg.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join("");
      const area = `${line}L${seg[seg.length - 1][0].toFixed(1)},${H - mb}L${seg[0][0].toFixed(1)},${H - mb}Z`;
      svg += `<path d="${area}" fill="url(#${gid})" stroke="none"/>`;
      svg += `<path d="${line}" fill="none" stroke="${COLORS[k]}" stroke-width="1.7" stroke-linejoin="round" style="filter:drop-shadow(0 0 3px ${COLORS[k]}88)"/>`;
    }
  });
  for (let i = 0; i <= 4; i++) {
    const t = since + ((now - since) * i) / 4;
    svg += `<text class="axis" x="${xs(t)}" y="${H - 3}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}">${fmtClock(t).slice(0, 5)}</text>`;
  }
  return `<div class="chart"><div class="chart-head"><b>${c.title}</b><span>${lastTxt} ${c.unit}</span></div><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none"><defs>${defs}</defs>${svg}</svg></div>`;
}

// -------------------------------------------------------------- evaluation

const DETECTOR_INFO = {
  threshold: "Single reading vs. bedside monitor limits (what most wards have today)",
  rules: "60 s / 5 min windows, persistence ≥70 %, signal-quality gate, windowed NEWS2",
  baseline: "Sustained deviation from the patient's own learned normal (EWMA state)",
  iforest: "Isolation Forest, unsupervised, trained on normal data only",
  ml: "Gradient-boosted trees on 89 streaming features",
  hybrid: "Rules for what, model for whether + early warning + NEWS2 ≥ 7 safety net",
};

function bar(value, max, bad = false, digits = 2, suffix = "") {
  if (value == null) return "–";
  const w = Math.max(2, Math.min(70, (value / (max || 1)) * 70));
  return `<span class="cellbar ${bad ? "bad" : ""}">${fmt(value, digits)}${suffix}<i style="width:${w}px"></i></span>`;
}

async function loadEval() {
  const [ev, mo] = await Promise.all([fetch("/api/evaluation").then((r) => r.json()), fetch("/api/model").then((r) => r.json())]);
  const body = $("#eval-body");
  if (!ev.available) {
    body.innerHTML = '<div class="card"><h2>No evaluation yet</h2><p class="muted">Run <code>vitalwatch evaluate</code> to replay the held-out test ward through every detector.</p></div>';
    return;
  }
  const rows = ev.detectors;
  const by = Object.fromEntries(rows.map((r) => [r.detector, r]));
  const ours = by[ev.primary] || rows[rows.length - 1];
  const base = by.threshold;
  const maxFa = Math.max(...rows.map((r) => r.false_alarms_per_patient_day || 0));
  const maxDelay = Math.max(...rows.map((r) => r.delay_median_s || 0));
  const reduction = base && base.false_alarms_per_patient_day ? 100 * (1 - ours.false_alarms_per_patient_day / base.false_alarms_per_patient_day) : null;

  let html = `<h2 class="page">Held-out test ward</h2>
  <p class="muted" style="margin:0">${ev.cohort.patients} patients × ${ev.cohort.hours} h (seed ${ev.cohort.seed}, never seen in training) ·
  ${ev.cohort.events} clinical events · ${ev.cohort.artifacts.toLocaleString()} artefacts / non-actionable episodes · ${ev.cohort.readings.toLocaleString()} readings</p>
  <div class="hero">
    <div class="kpi good"><label>False alarms vs. bedside limits</label><b>${reduction == null ? "–" : "−" + fmt(reduction, 1) + "%"}</b><small>${fmt(base?.false_alarms_per_patient_day, 1)} → ${fmt(ours.false_alarms_per_patient_day, 2)} per patient-day</small></div>
    <div class="kpi"><label>Events detected (${esc(ours.detector)})</label><b>${fmt(100 * ours.recall, 1)}%</b><small>${ours.detected} of ${ours.events} · ${ours.missed} missed</small></div>
    <div class="kpi"><label>Alert precision (PPV)</label><b>${fmt(100 * ours.ppv, 1)}%</b><small>bedside limits: ${fmt(100 * (base?.ppv || 0), 1)}%</small></div>
    <div class="kpi"><label>Median detection delay</label><b>${fmt(ours.delay_median_s / 60, 1)} min</b><small>from physiological onset · p90 ${fmt(ours.delay_p90_s / 60, 1)} min</small></div>
  </div>
  <section class="card"><div class="card-title"><span>Detector comparison</span><small>same data, same alert state machine</small></div>
  <table class="table"><thead><tr><th>Detector</th><th class="desc">How it decides</th><th>Recall</th><th>Missed</th><th>PPV</th><th>False alarms / patient-day</th><th>Median delay</th><th>p90 delay</th></tr></thead><tbody>`;
  for (const r of rows) {
    html += `<tr class="${r.detector === ev.primary ? "ours" : ""}"><td>${esc(r.detector)}</td><td class="desc">${esc(DETECTOR_INFO[r.detector] || "")}</td>
      <td>${fmt(100 * r.recall, 1)}%</td><td>${r.missed}</td><td>${fmt(100 * (r.ppv || 0), 1)}%</td>
      <td>${bar(r.false_alarms_per_patient_day, maxFa, true)}</td><td>${bar(r.delay_median_s, maxDelay, false, 0, " s")}</td><td>${fmt(r.delay_p90_s)} s</td></tr>`;
  }
  html += "</tbody></table></section>";

  const lat = ev.latency || {};
  html += `<div class="two">
    <div class="card"><div class="card-title"><span>Throughput &amp; processing cost</span></div>
      <p class="muted" style="margin:0">Offline replay, all six detectors at once, one Python process.</p>
      <ol><li><code>${fmt(lat.mean_us_per_reading, 0)} µs</code> mean processing time per reading</li>
      <li><code>${Math.round(lat.readings_per_s || 0).toLocaleString()}</code> readings / s → ~${Math.round((lat.readings_per_s || 0) * 5).toLocaleString()} beds at one reading every 5 s</li>
      <li>Live end-to-end latency is shown on the ward view and measured by <code>vitalwatch bench</code>.</li></ol></div>
    <div class="card"><div class="card-title"><span>Model</span></div>${mo.available ? `<p class="muted" style="margin:0">Gradient-boosted trees, ${mo.gbm.iterations} iterations · validation AUROC <b>${mo.reading_level.gbm_auroc}</b>, AUPRC <b>${mo.reading_level.gbm_auprc}</b> · Isolation Forest AUROC ${mo.reading_level.iforest_auroc}</p>
      <ol>${mo.feature_importance.slice(0, 6).map((f) => `<li><code>${esc(f.feature)}</code> ${fmt(f.importance, 3)}</li>`).join("")}</ol>` : '<p class="muted">No model trained.</p>'}</div>
  </div>`;

  if (ev.figures?.length) {
    html += '<div class="figs">' + ev.figures.map((f) => `<figure><img src="/figures/${esc(f.file)}" alt="${esc(f.caption)}" loading="lazy"><figcaption>${esc(f.caption)}</figcaption></figure>`).join("") + "</div>";
  }
  body.innerHTML = html;
  state.evalLoaded = true;
}

async function loadAudit() {
  const rows = await fetch("/api/audit").then((r) => r.json());
  $("#audit-table tbody").innerHTML = rows.length
    ? rows.map((a) => `<tr><td>${new Date(a.ts * 1000).toLocaleString()}</td><td>${esc(a.actor)}</td><td>${esc(a.action)}</td><td>${esc(a.patient_id)}</td><td><code>${esc(a.episode_id.slice(0, 8))}</code></td><td style="text-align:left;white-space:normal">${esc(a.note)}</td></tr>`).join("")
    : '<tr><td colspan="6" class="muted" style="text-align:center">Nothing acknowledged yet.</td></tr>';
}

// ------------------------------------------------------------ deep links

let hashApplied = false;
function applyView() {
  // #view=eval|audit switches view straight away (those views don't need live data)
  const view = new URLSearchParams(location.hash.slice(1)).get("view");
  if (view) $(`.nav[data-view="${CSS.escape(view)}"]`)?.click();
}

function applyHash() {
  // #patient=PT-XXXX opens that patient, #patient=top the most acute one - once live data has arrived
  if (hashApplied) return;
  hashApplied = true;
  let pid = new URLSearchParams(location.hash.slice(1)).get("patient");
  if (pid === "top") pid = [...state.patients.keys()].sort((a, b) => acuity(b) - acuity(a))[0];
  if (pid && state.patients.has(pid)) openDrawer(pid);
}

// ------------------------------------------------------------------ wiring

function wire() {
  $$(".nav").forEach((b) => b.addEventListener("click", () => {
    $$(".nav").forEach((x) => x.classList.toggle("active", x === b));
    for (const v of ["ward", "eval", "audit"]) $(`#view-${v}`).classList.toggle("hidden", v !== b.dataset.view);
    if (b.dataset.view === "eval" && !state.evalLoaded) loadEval();
    if (b.dataset.view === "audit") loadAudit();
  }));
  $$("#sort button").forEach((b) => b.addEventListener("click", () => {
    $$("#sort button").forEach((x) => x.classList.toggle("on", x === b));
    state.sort = b.dataset.sort; state.order = ""; arrangeGrid();
  }));
  $("#only-alerting").addEventListener("change", (e) => { state.onlyAlerting = e.target.checked; state.order = ""; arrangeGrid(); });
  $$("#feed-mode button").forEach((b) => b.addEventListener("click", () => {
    $$("#feed-mode button").forEach((x) => x.classList.toggle("on", x === b));
    state.feedMode = b.dataset.feed; renderFeed();
  }));
  $$("#d-range button").forEach((b) => b.addEventListener("click", () => {
    $$("#d-range button").forEach((x) => x.classList.toggle("on", x === b));
    state.drawerMin = Number(b.dataset.min); loadDrawer();
  }));
  document.addEventListener("click", (e) => {
    const ack = e.target.closest("[data-ack]");
    if (ack) { e.stopPropagation(); openAck(ack.dataset.ack); return; }
    if (e.target.closest("[data-close]")) closeDrawer();
    if (e.target.closest("[data-cancel]")) $("#ack-dialog").classList.add("hidden");
    const card = e.target.closest(".feed .alert-card");
    if (card && !e.target.closest("button")) openDrawer(card.dataset.pid);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#ack-dialog").classList.contains("hidden")) $("#ack-dialog").classList.add("hidden");
    else closeDrawer();
  });
  $("#ack-form").addEventListener("submit", submitAck);
  setInterval(() => { if (state.drawerPid) loadDrawer(); }, 5000);
  window.addEventListener("resize", () => { for (const pid of state.patients.keys()) updateTile(pid); });
}

wire();
applyView();
connect();
