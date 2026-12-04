// VitalWatch central station - vanilla JS, no build step, works offline.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const SEV_RANK = { high: 3, medium: 2, low: 1 };
const COLORS = { hr: "#3ddc84", spo2: "#38c6f4", rr: "#f7d046", sbp: "#ff6b81", dbp: "#ff9aa9", temp: "#ff9f43", risk: "#b693ff" };

// mirrors processing/detectors.py LIMITS (alarm, severe) - used only for colouring numbers
const LIMITS = {
  hr: { hi: [130, 150], lo: [45, 38] },
  spo2: { lo: [90, 85] },
  rr: { hi: [25, 30], lo: [8, 6] },
  sbp: { hi: [185, 200], lo: [90, 80] },
  temp: { hi: [38.4, 39.2], lo: [35.0, 34.0] },
};
const NORMAL = { hr: [51, 90], spo2: [96, 100], rr: [12, 20], sbp: [111, 219], temp: [36.1, 38.0] };

const state = {
  keys: [],
  patients: new Map(), // pid -> {meta, latest, trend}
  tiles: new Map(),
  episodes: new Map(),
  byPatient: new Map(),
  feed: [],
  stats: {},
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

function flag(sig, v, scale2) {
  if (v == null) return "";
  const L = LIMITS[sig];
  if (!L) return "";
  let lo = L.lo;
  if (sig === "spo2" && scale2) lo = [85, 80];
  if (L.hi && v > L.hi[1]) return "crit";
  if (lo && v < lo[1]) return "crit";
  if (L.hi && v > L.hi[0]) return "warn";
  if (lo && v < lo[0]) return "warn";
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

const fmt = (v, d = 0) => (v == null || Number.isNaN(v) ? "–" : Number(v).toFixed(d));
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1).replaceAll("_", " ") : "");

function store(key, value) {
  try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { return null; }
}

// ------------------------------------------------------------------- tiles

function makeTile(pid) {
  const el = document.createElement("article");
  el.className = "tile";
  el.tabIndex = 0;
  el.dataset.pid = pid;
  el.innerHTML = `
    <div class="t-head"><span class="t-bed"></span><span class="t-pid"></span>
      <span class="news" title="NEWS2 on 60 s window medians"><span>NEWS2</span><b>–</b></span></div>
    <div class="t-sub"></div>
    <div class="vitals">
      <div class="v hr"><label>HR</label><b>–</b><small>bpm</small></div>
      <div class="v spo2"><label>SpO₂</label><b>–</b><small>%</small></div>
      <div class="v bp"><label>BP</label><b>–</b><small>mmHg</small></div>
      <div class="v rr small"><label>RR</label><b>–</b><small>/min</small></div>
      <div class="v temp small"><label>Temp</label><b>–</b><small>°C</small></div>
      <div class="v small map"><label>MAP</label><b style="color:#c9a6ff">–</b><small>mmHg</small></div>
    </div>
    <canvas class="spark" aria-hidden="true"></canvas>
    <div class="t-foot"><span>model risk</span><div class="riskbar"><i></i></div><span class="risk-num">–</span></div>
    <div class="t-alert"></div>`;
  const refs = {
    bed: $(".t-bed", el), pid: $(".t-pid", el), news: $(".news", el), newsB: $(".news b", el), sub: $(".t-sub", el),
    hr: $(".v.hr", el), spo2: $(".v.spo2", el), bp: $(".v.bp", el), rr: $(".v.rr", el), temp: $(".v.temp", el), map: $(".v.map", el),
    spark: $(".spark", el), risk: $(".riskbar", el), riskI: $(".riskbar i", el), riskNum: $(".risk-num", el), alert: $(".t-alert", el),
  };
  el.addEventListener("click", () => openDrawer(pid));
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDrawer(pid); } });
  state.tiles.set(pid, { el, refs });
  return el;
}

function setVital(cell, value, digits, cls) {
  const b = $("b", cell);
  b.textContent = fmt(value, digits);
  cell.classList.toggle("warn", cls === "warn");
  cell.classList.toggle("crit", cls === "crit");
  cell.classList.toggle("na", value == null);
}

function activeFor(pid) {
  return (state.byPatient.get(pid) || []).filter((e) => e.status === "active");
}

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

  refs.bed.textContent = m.bed || L.bed || "–";
  refs.pid.textContent = pid;
  const tags = [];
  if (L.on_oxygen ?? m.on_oxygen) tags.push('<span class="tag">O₂</span>');
  if (scale2) tags.push('<span class="tag" title="SpO2 target 88-92%">scale 2</span>');
  if (L.consciousness && L.consciousness !== "A") tags.push('<span class="tag" style="color:#ff9f43;background:rgba(255,159,67,.12)">new confusion</span>');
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

  refs.newsB.textContent = L.news2 ?? "–";
  refs.news.className = `news b-${L.news2_band || "low"}`;
  const risk = L.risk;
  refs.riskI.style.width = risk == null ? "0" : `${Math.round(risk * 100)}%`;
  refs.risk.classList.toggle("hot", risk != null && risk >= 0.5);
  refs.riskNum.textContent = risk == null ? "n/a" : risk.toFixed(2);

  const ep = topEpisode(pid);
  el.classList.remove("sev-high", "sev-medium", "sev-low", "unack");
  if (ep) {
    const sev = ep.severity_name || "low";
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
  drawSpark(refs.spark, p.trend);
}

function drawSpark(canvas, trend) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w) return;
  if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!trend || trend.length < 2) return;
  const series = [["hr", 30], ["spo2", 8]];
  for (const [key, minSpan] of series) {
    const k = idx(key);
    const vals = trend.map((r) => r[k]).filter((v) => v != null);
    if (vals.length < 2) continue;
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi - lo < minSpan) { const c = (hi + lo) / 2; lo = c - minSpan / 2; hi = c + minSpan / 2; }
    const n = trend.length;
    ctx.beginPath();
    let started = false;
    trend.forEach((r, i) => {
      const v = r[k];
      if (v == null) { started = false; return; }
      const x = (i / (n - 1)) * (w - 4) + 2;
      const y = h - 3 - ((v - lo) / (hi - lo)) * (h - 6);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = COLORS[key];
    ctx.globalAlpha = key === "hr" ? 0.95 : 0.8;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.stroke();
    const last = trend[n - 1][k];
    if (last != null) {
      ctx.beginPath();
      ctx.arc(w - 2, h - 3 - ((last - lo) / (hi - lo)) * (h - 6), 2.2, 0, Math.PI * 2);
      ctx.fillStyle = COLORS[key];
      ctx.fill();
    }
  }
  ctx.globalAlpha = 1;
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
  for (const pid of pids) {
    const t = state.tiles.get(pid);
    if (t) t.el.classList.toggle("hidden", !visible.includes(pid));
  }
  for (const pid of visible) {
    const t = state.tiles.get(pid);
    if (t) grid.appendChild(t.el);
  }
  if (!visible.length && state.onlyAlerting) {
    if (!$("#grid-empty")) grid.insertAdjacentHTML("beforeend", '<div id="grid-empty" class="empty"><b>No active alerts</b>Every patient is within their expected range.</div>');
  } else $("#grid-empty")?.remove();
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
  const status = opts.transition ? `<span class="sevtag ${e.status === "resolved" ? "resolved" : esc(e.severity_name)}">${esc(e.status)}</span>` : `<span class="sevtag ${esc(sev)}">${esc(sev)}</span>`;
  const when = opts.transition ? e.ts : e.raised_ts ?? e.ts;
  return `<div class="alert-card ${esc(sev)} ${opts.fresh ? "fresh" : ""}" data-pid="${esc(e.patient_id)}">
    <div class="ac-top"><span class="bed">${esc(e.bed)}</span><b>${esc(cap(e.category))}</b>${status}<time>${esc(ago(when))}</time></div>
    ${reasons ? `<ul class="ac-reasons">${reasons}</ul>` : ""}
    <div class="ac-meta"><span>${esc(e.detector || "")}${e.news2 != null ? ` · NEWS2 ${e.news2}` : ""}</span>${ack}</div>
  </div>`;
}

function renderFeed(freshId) {
  const list = $("#feed-list");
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
  list.innerHTML = html;
}

// --------------------------------------------------------------------- kpis

function renderKpis() {
  const s = state.stats;
  $("#k-patients").textContent = s.patients ?? "–";
  $("#k-readings").textContent = `${(s.readings || 0).toLocaleString()} readings`;
  $("#k-active").textContent = s.active_alerts ?? "–";
  const bs = s.active_by_severity || {};
  $("#k-sev").innerHTML = ["high", "medium", "low"].filter((k) => bs[k]).map((k) => `<span class="${k}">${bs[k]} ${k}</span>`).join("") || "none";
  $("#k-unack").textContent = s.unacknowledged ?? "–";
  $("#k-rate").textContent = s.readings_per_s ?? "–";
  const p50 = s.latency_alert_p50_ms ?? s.latency_reading_p50_ms;
  const p95 = s.latency_alert_p95_ms ?? s.latency_reading_p95_ms;
  $("#k-lat").textContent = p50 == null ? "–" : `${fmt(p50)} ms`;
  $("#k-lat2").textContent = p95 == null ? "median, gateway → screen" : `median · p95 ${fmt(p95)} ms`;
  if (s.suppressed_pct != null) {
    $("#k-supp").textContent = `−${fmt(s.suppressed_pct, 1)}%`;
    $("#k-supp2").textContent = `${s.alerts_raised} raised here vs ${s.naive_alarms} from bedside limits`;
  }
  $("#clock").textContent = fmtClock(s.sim_now);
}

// -------------------------------------------------------------- websocket

let retry = 1000;
function connect() {
  const conn = $("#conn");
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onopen = () => { conn.textContent = "live"; conn.className = "conn live"; retry = 1000; };
  ws.onclose = () => {
    conn.textContent = "reconnecting"; conn.className = "conn down";
    setTimeout(connect, retry);
    retry = Math.min(retry * 2, 10000);
  };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
}

function handle(msg) {
  if (msg.type === "snapshot") {
    state.keys = msg.trend_keys;
    state.stats = msg.stats;
    state.patients = new Map(Object.entries(msg.patients));
    state.episodes = new Map(msg.episodes.map((e) => [e.episode_id, e]));
    state.feed = msg.feed;
    indexEpisodes();
    $("#grid").innerHTML = "";
    state.tiles.clear();
    state.order = "";
    for (const pid of state.patients.keys()) updateTile(pid);
    arrangeGrid();
    renderFeed();
    renderKpis();
    applyHash();
  } else if (msg.type === "tick") {
    state.stats = msg.stats;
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
    for (const pid of state.patients.keys()) updateTile(pid);
    arrangeGrid();
    renderFeed();
    renderKpis();
  } else if (msg.type === "alert") {
    const a = msg.alert;
    state.episodes.set(msg.episode.episode_id, msg.episode);
    state.feed.unshift(a);
    if (state.feed.length > 300) state.feed.length = 300;
    indexEpisodes();
    updateTile(a.patient_id);
    renderFeed(a.status === "raised" ? a.episode_id : null);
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
  el.style.borderLeftColor = sev === "high" ? "var(--high)" : sev === "ok" ? "var(--ok)" : "var(--medium)";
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
  $("#d-title").textContent = `Bed ${m.bed || "?"} · ${pid}`;
  $("#d-sub").textContent = [cap(m.condition || ""), m.age_band && `age ${m.age_band}`, m.on_oxygen && "on supplemental O₂",
    m.spo2_scale === 2 && "SpO₂ scale 2 (target 88–92%)", `NEWS2 ${L.news2 ?? "–"}`, L.risk != null && `model risk ${L.risk.toFixed(2)}`].filter(Boolean).join(" · ");

  const base = m.baseline || {};
  const cells = [["hr", "HR", "bpm", 0], ["spo2", "SpO₂", "%", 0], ["rr", "RR", "/min", 0], ["sbp", "SBP", "mmHg", 0], ["dbp", "DBP", "mmHg", 0], ["temp", "Temp", "°C", 1]];
  $("#d-now").innerHTML = cells.map(([k, label, unit, d]) => {
    const cls = flag(k, L[k], m.spo2_scale === 2);
    const kk = k === "sbp" || k === "dbp" ? "bp" : k;
    return `<div class="v ${kk} ${cls}"><label>${label}</label><b>${fmt(L[k], d)}</b><small>${unit}</small><small class="base">usual ${fmt(base[k], d)}</small></div>`;
  }).join("");

  // alert spans from transitions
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
    { keys: ["spo2"], title: "SpO₂", unit: "%", normal: m.spo2_scale === 2 ? [88, 92] : NORMAL.spo2 },
    { keys: ["rr"], title: "Respiratory rate", unit: "/min", normal: NORMAL.rr },
    { keys: ["sbp", "dbp"], title: "Blood pressure", unit: "mmHg", normal: null },
    { keys: ["temp"], title: "Temperature", unit: "°C", normal: NORMAL.temp, digits: 1 },
  ];
  $("#d-charts").innerHTML = charts.map((c) => chart(c, data.points, data.since, data.now, spanList)).join("");

  const eps = [...state.episodes.values()].filter((e) => e.patient_id === pid).sort((a, b) => b.last_ts - a.last_ts);
  $("#d-alerts").innerHTML = eps.length ? eps.map((e) => alertCard(e)).join("") : '<div class="empty">No alerts for this patient in this session.</div>';
}

function chart(c, points, since, now, spans) {
  const W = 820, H = 110, ml = 36, mr = 8, mt = 8, mb = 16;
  const xs = (t) => ml + ((t - since) / Math.max(now - since, 1)) * (W - ml - mr);
  const vals = points.flatMap((p) => c.keys.map((k) => p[k])).filter((v) => v != null);
  const last = points.length ? points[points.length - 1] : {};
  const lastTxt = c.keys.map((k) => fmt(last[k], c.digits || 0)).join("/");
  if (vals.length < 2) {
    return `<div class="chart"><div class="chart-head"><b>${c.title}</b><span>no data</span></div><svg viewBox="0 0 ${W} ${H}"></svg></div>`;
  }
  let lo = Math.min(...vals), hi = Math.max(...vals);
  if (c.normal) { lo = Math.min(lo, c.normal[0]); hi = Math.max(hi, c.normal[1]); }
  const pad = (hi - lo) * 0.08 || 1;
  lo -= pad; hi += pad;
  const ys = (v) => mt + (1 - (v - lo) / (hi - lo)) * (H - mt - mb);
  let svg = "";
  for (let i = 0; i <= 3; i++) {
    const v = lo + ((hi - lo) * i) / 3;
    svg += `<line class="grid-line" x1="${ml}" x2="${W - mr}" y1="${ys(v)}" y2="${ys(v)}"/><text class="axis" x="${ml - 4}" y="${ys(v) + 3}" text-anchor="end">${fmt(v, c.digits || 0)}</text>`;
  }
  if (c.normal) svg += `<rect class="band" x="${ml}" width="${W - ml - mr}" y="${ys(c.normal[1])}" height="${ys(c.normal[0]) - ys(c.normal[1])}"/>`;
  for (const s of spans) {
    const x0 = Math.max(ml, xs(s.start)), x1 = Math.min(W - mr, xs(s.end));
    if (x1 > x0) svg += `<rect class="alert-span ${s.sev}" x="${x0}" width="${x1 - x0}" y="${mt}" height="${H - mt - mb}"><title>${esc(cap(s.cat))}</title></rect><line class="alert-mark" x1="${x0}" x2="${x0}" y1="${mt}" y2="${H - mb}"/>`;
  }
  for (const k of c.keys) {
    let d = "", pen = false;
    for (const p of points) {
      if (p[k] == null) { pen = false; continue; }
      d += `${pen ? "L" : "M"}${xs(p.ts).toFixed(1)},${ys(p[k]).toFixed(1)}`;
      pen = true;
    }
    svg += `<path d="${d}" fill="none" stroke="${COLORS[k]}" stroke-width="1.6" stroke-linejoin="round"/>`;
  }
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const t = since + ((now - since) * i) / ticks;
    svg += `<text class="axis" x="${xs(t)}" y="${H - 3}" text-anchor="${i === 0 ? "start" : i === ticks ? "end" : "middle"}">${fmtClock(t).slice(0, 5)}</text>`;
  }
  return `<div class="chart"><div class="chart-head"><b>${c.title}</b><span>${lastTxt} ${c.unit}</span></div><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${svg}</svg></div>`;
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

  let html = `<h2 style="margin:6px 0 4px">Held-out test ward</h2>
  <p class="muted" style="margin:0 0 12px">${ev.cohort.patients} patients × ${ev.cohort.hours} h (seed ${ev.cohort.seed}, never seen in training) ·
  ${ev.cohort.events} clinical events · ${ev.cohort.artifacts.toLocaleString()} artefacts / non-actionable episodes · ${ev.cohort.readings.toLocaleString()} readings</p>
  <div class="hero">
    <div class="kpi good"><label>False alarms vs. bedside limits</label><b>${reduction == null ? "–" : "−" + fmt(reduction, 1) + "%"}</b><small>${fmt(base?.false_alarms_per_patient_day, 1)} → ${fmt(ours.false_alarms_per_patient_day, 2)} per patient-day</small></div>
    <div class="kpi"><label>Events detected (${esc(ours.detector)})</label><b>${fmt(100 * ours.recall, 1)}%</b><small>${ours.detected} of ${ours.events} · ${ours.missed} missed</small></div>
    <div class="kpi"><label>Alert precision (PPV)</label><b>${fmt(100 * ours.ppv, 1)}%</b><small>bedside limits: ${fmt(100 * (base?.ppv || 0), 1)}%</small></div>
    <div class="kpi"><label>Median detection delay</label><b>${fmt(ours.delay_median_s / 60, 1)} min</b><small>from physiological onset · p90 ${fmt(ours.delay_p90_s / 60, 1)} min</small></div>
  </div>
  <table class="table"><thead><tr><th>Detector</th><th class="desc">How it decides</th><th>Recall</th><th>Missed</th><th>PPV</th><th>False alarms / patient-day</th><th>Median delay</th><th>p90 delay</th></tr></thead><tbody>`;
  for (const r of rows) {
    html += `<tr class="${r.detector === ev.primary ? "ours" : ""}"><td>${esc(r.detector)}</td><td class="desc">${esc(DETECTOR_INFO[r.detector] || "")}</td>
      <td>${fmt(100 * r.recall, 1)}%</td><td>${r.missed}</td><td>${fmt(100 * (r.ppv || 0), 1)}%</td>
      <td>${bar(r.false_alarms_per_patient_day, maxFa, true)}</td><td>${bar(r.delay_median_s, maxDelay, false, 0, " s")}</td><td>${fmt(r.delay_p90_s)} s</td></tr>`;
  }
  html += "</tbody></table>";

  const lat = ev.latency || {};
  html += `<div class="two" style="margin-top:12px">
    <div class="card"><h2>Throughput &amp; processing latency</h2>
      <p class="muted">Offline replay, all six detectors at once, single Python process.</p>
      <ol><li><code>${fmt(lat.mean_us_per_reading, 0)} µs</code> mean processing time per reading</li>
      <li><code>${Math.round(lat.readings_per_s || 0).toLocaleString()}</code> readings / s → ~${Math.round((lat.readings_per_s || 0) / 0.2).toLocaleString()} beds at one reading every 5 s</li>
      <li>Live end-to-end latency is shown in the header and measured by <code>vitalwatch bench</code>.</li></ol></div>
    <div class="card"><h2>Model</h2>${mo.available ? `<p class="muted">Gradient-boosted trees, ${mo.gbm.iterations} iterations · validation AUROC <b>${mo.reading_level.gbm_auroc}</b>, AUPRC <b>${mo.reading_level.gbm_auprc}</b> · Isolation Forest AUROC ${mo.reading_level.iforest_auroc}</p>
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
  // #view=eval|audit switches tab straight away (those views don't need live data)
  const view = new URLSearchParams(location.hash.slice(1)).get("view");
  if (view) $(`.tab[data-view="${CSS.escape(view)}"]`)?.click();
}

function applyHash() {
  // #patient=PT-XXXX opens that patient, #patient=top the most acute one - once live data has arrived
  if (hashApplied) return;
  hashApplied = true;
  const params = new URLSearchParams(location.hash.slice(1));
  let pid = params.get("patient");
  if (pid === "top") pid = [...state.patients.keys()].sort((a, b) => acuity(b) - acuity(a))[0];
  if (pid && state.patients.has(pid)) openDrawer(pid);
}

// ------------------------------------------------------------------ wiring

function wire() {
  $$(".tab").forEach((b) => b.addEventListener("click", () => {
    $$(".tab").forEach((x) => x.classList.toggle("active", x === b));
    for (const v of ["ward", "eval", "audit"]) $(`#view-${v}`).classList.toggle("hidden", v !== b.dataset.view);
    $("#kpis").classList.toggle("hidden", b.dataset.view !== "ward");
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
