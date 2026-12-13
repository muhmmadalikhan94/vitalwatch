// VitalWatch central station. Vanilla JS, no build step.

import { Globe } from "./globe.js?v=4";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const SEV_RANK = { high: 3, medium: 2, low: 1 };
const INK = "#2f2b6b", VIOLET = "#6f5fe8", LILAC = "#c5bffa", AMBER = "#ef9a2d", ROSE = "#d92d5c";

// mirrors processing/detectors.py LIMITS (alarm, severe); only used to colour numbers
const LIMITS = {
  hr: { hi: [130, 150], lo: [45, 38] },
  spo2: { lo: [90, 85] },
  rr: { hi: [25, 30], lo: [8, 6] },
  sbp: { hi: [185, 200], lo: [90, 80] },
  temp: { hi: [38.4, 39.2], lo: [35.0, 34.0] },
};
const NORMAL = { hr: [51, 90], spo2: [96, 100], rr: [12, 20], temp: [36.1, 38.0] };
const VIEWS = ["ward", "beds", "eval", "audit"];

const state = {
  view: "ward",
  keys: [],
  patients: new Map(),
  tiles: new Map(),
  episodes: new Map(),
  byPatient: new Map(),
  feed: [],
  stats: {},
  sort: "bed",
  query: "",
  onlyAlerting: false,
  feedMode: "active",
  burdenStep: 1,
  trend: [],
  trendAt: null,
  drawerPid: null,
  drawerMin: 60,
  drawerFrom: null,
  charts: [],
  ackTarget: null,
  order: "",
  evalLoaded: false,
};

// ----------------------------------------------------------------- helpers

const idx = (k) => state.keys.indexOf(k);
const fmt = (v, d = 0) => (v == null || Number.isNaN(v) ? "–" : Number(v).toFixed(d));
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1).replaceAll("_", " ") : "");
const conditionName = (c) => (c === "copd" ? "COPD" : cap(c || ""));
const bedNo = (bed) => String(bed || "?").replace(/^\D+/, "") || bed;
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;
const count = (v) => (v == null ? "–" : Number(v).toLocaleString("en-GB"));

function flag(sig, v, scale2) {
  const L = LIMITS[sig];
  if (v == null || !L) return "";
  const lo = sig === "spo2" && scale2 ? [85, 80] : L.lo;
  if ((L.hi && v > L.hi[1]) || (lo && v < lo[1])) return "crit";
  if ((L.hi && v > L.hi[0]) || (lo && v < lo[0])) return "warn";
  return "";
}

const clock = (ts, secs = true) => (ts ? new Date(ts * 1000).toLocaleTimeString("en-GB", secs ? {} : { hour: "2-digit", minute: "2-digit" }) : "--:--");

function ago(ts) {
  const now = state.stats.sim_now;
  if (!ts || !now) return "";
  const s = Math.max(0, now - ts);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min ago`;
}
const agoTag = (ts) => `<time data-ago="${ts}">${ago(ts)}</time>`;

// An alert keeps the NEWS2 it was raised with, but next to an open alert staff need the score of right now.
const newsNow = (pid) => `NEWS2 ${state.patients.get(pid)?.latest?.news2 ?? "–"}`;
const newsTag = (pid) => `<data data-news="${esc(pid)}">${newsNow(pid)}</data>`;

function refreshTags() {
  for (const el of $$("[data-ago], [data-news]")) {
    const t = el.dataset.news ? newsNow(el.dataset.news) : ago(Number(el.dataset.ago));
    if (el.textContent !== t) el.textContent = t;
  }
}

// Only touch the DOM when the markup really changed, so clicks, focus and hover survive the 1 s tick.
// Relative times and current scores are left out of the comparison, refreshTags() updates them in place.
function setHtml(el, html) {
  const key = html.replace(/(<(?:time|data)[^>]*>)[^<]*/g, "$1");
  if (el._key === key) return;
  el._key = key;
  el.innerHTML = html;
}

function store(key, value) {
  try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch { return null; }
}

function showTip(x, y, title, lines) {
  const tip = $("#tip");
  tip.replaceChildren();
  const b = document.createElement("b");
  b.textContent = title;
  tip.append(b, ...lines.map((l) => { const s = document.createElement("span"); s.textContent = l; return s; }));
  tip.classList.remove("hidden");
  const r = tip.getBoundingClientRect();
  tip.style.left = `${Math.min(Math.max(8, x - r.width / 2), innerWidth - r.width - 8)}px`;
  tip.style.top = `${y - r.height - 14 > 8 ? y - r.height - 14 : y + 18}px`;
}
const hideTip = () => $("#tip").classList.add("hidden");

// ------------------------------------------------------------------- beds

function makeTile(pid) {
  const el = document.createElement("article");
  el.className = "tile";
  el.tabIndex = 0;
  el.setAttribute("role", "button");
  el.innerHTML = `
    <div class="t-head"><span class="t-bed"></span><div class="t-who"><b></b><small></small></div></div>
    <div class="tags"></div>
    <div class="vitals">
      <div class="v hr"><small>Heart rate</small><b></b></div>
      <div class="v spo2"><small>SpO₂</small><b></b></div>
    </div>
    <div class="vitals minor">
      <div class="v bp"><small>Pressure</small><b></b></div>
      <div class="v rr"><small>Resp.</small><b></b></div>
      <div class="v temp"><small>Temp.</small><b></b></div>
    </div>
    <div class="spark" aria-hidden="true"><div><span>HR</span><span>SpO₂</span></div><canvas></canvas></div>
    <div class="meter"><span>Model risk</span><b></b><div class="bar"><i></i></div></div>
    <div class="t-alert"></div>`;
  const q = (s) => $(s, el);
  const refs = {
    bed: q(".t-bed"), name: q(".t-who b"), pid: q(".t-who small"), tags: q(".tags"), hr: q(".hr"), spo2: q(".spo2"), bp: q(".bp"),
    rr: q(".rr"), temp: q(".temp"), canvas: q("canvas"), risk: q(".meter b"), riskBar: q(".meter i"), alert: q(".t-alert"),
  };
  el.addEventListener("click", () => openDrawer(pid));
  el.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openDrawer(pid); } });
  state.tiles.set(pid, { el, refs });
  return el;
}

function setVital(cell, text, unit, cls, missing) {
  setHtml($("b", cell), `${text}${unit && !missing ? `<u>${unit}</u>` : ""}`);
  cell.classList.toggle("warn", cls === "warn");
  cell.classList.toggle("crit", cls === "crit");
  cell.classList.toggle("na", missing);
}

const activeFor = (pid) => (state.byPatient.get(pid) || []).filter((e) => e.status === "active");

function topEpisode(pid) {
  return activeFor(pid).sort((a, b) => (SEV_RANK[b.severity_name] || 0) - (SEV_RANK[a.severity_name] || 0) || b.last_ts - a.last_ts)[0];
}

const meanPressure = (L) => (L.sbp != null && L.dbp != null ? Math.round((L.sbp + 2 * L.dbp) / 3) : null);

function tagsFor(m, L) {
  const tags = [];
  if (L.news2 != null) tags.push(`<span class="chip ${esc(L.news2_band || "low")}">NEWS2 ${L.news2}</span>`);
  if (L.on_oxygen ?? m.on_oxygen) tags.push('<span class="chip soft">On O₂</span>');
  if ((L.spo2_scale || m.spo2_scale) === 2) tags.push('<span class="chip soft" title="SpO2 target 88 to 92%">Scale 2</span>');
  if (L.consciousness && L.consciousness !== "A") tags.push('<span class="chip medium">New confusion</span>');
  return tags.join("");
}

function updateTile(pid) {
  const p = state.patients.get(pid);
  if (!p) return;
  let t = state.tiles.get(pid);
  if (!t) { $("#grid").appendChild(makeTile(pid)); t = state.tiles.get(pid); state.order = ""; }
  const { el, refs } = t;
  const m = p.meta || {}, L = p.latest || {};
  const scale2 = (L.spo2_scale || m.spo2_scale) === 2;

  refs.bed.textContent = bedNo(m.bed || L.bed);
  refs.name.textContent = conditionName(m.condition) || "Patient";
  refs.pid.textContent = `${pid}${m.age_band ? `, age ${m.age_band}` : ""}`;
  setHtml(refs.tags, tagsFor(m, L));
  setVital(refs.hr, fmt(L.hr), "bpm", flag("hr", L.hr), L.hr == null);
  setVital(refs.spo2, fmt(L.spo2), "%", flag("spo2", L.spo2, scale2), L.spo2 == null);
  const map = meanPressure(L);
  setVital(refs.bp, L.sbp == null ? "–" : `${fmt(L.sbp)}/${fmt(L.dbp)}`, "", map != null && map < 65 ? "crit" : flag("sbp", L.sbp), L.sbp == null);
  setVital(refs.rr, fmt(L.rr), "", flag("rr", L.rr), L.rr == null);
  setVital(refs.temp, L.temp == null ? "–" : `${fmt(L.temp, 1)}°`, "", flag("temp", L.temp), L.temp == null);
  refs.risk.textContent = L.risk == null ? "n/a" : `${Math.round(L.risk * 100)}%`;
  refs.riskBar.style.width = `${Math.round((L.risk || 0) * 100)}%`;

  const ep = topEpisode(pid);
  const sev = ep ? ep.severity_name || "low" : "";
  const hidden = el.classList.contains("hidden");
  el.className = `tile${sev ? ` sev-${sev}` : ""}${hidden ? " hidden" : ""}${state.stats.sim_now && L.ts && state.stats.sim_now - L.ts > 120 ? " stale" : ""}`;
  if (ep) {
    const more = activeFor(pid).length - 1;
    refs.alert.className = `t-alert on ${sev}${ep.acknowledged ? " acked" : ""}`;
    setHtml(refs.alert, `<b>${esc(cap(ep.category))}${more ? ` +${more}` : ""}</b>${ep.acknowledged ? `<span>Seen by ${esc(ep.acknowledged.by)}</span>` : agoTag(ep.raised_ts)}`);
  } else {
    refs.alert.className = "t-alert";
    setHtml(refs.alert, "");
  }
  el.setAttribute("aria-label", `Bed ${bedNo(m.bed)}, ${conditionName(m.condition)}, NEWS2 ${L.news2 ?? "unknown"}${ep ? `, ${sev} alert: ${cap(ep.category)}` : ""}`);
  drawSpark(refs.canvas, p.trend);
}

// Last 15 minutes. Heart rate: each capsule spans the lowest to highest reading of its slice.
// SpO2: a line in its own strip underneath, so the two scales never share an axis.
function drawSpark(canvas, trend) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  const dpr = window.devicePixelRatio || 1;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!trend || trend.length < 2) return;
  const split = (h * 2.1) / 3.1;
  const scale = (vals, span, top, bottom) => {
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi - lo < span) { const c = (hi + lo) / 2; lo = c - span / 2; hi = c + span / 2; }
    return (v) => bottom - ((v - lo) / (hi - lo)) * (bottom - top);
  };
  const full = 180, kh = idx("hr"), ks = idx("spo2");
  const x0 = w - (Math.min(trend.length, full) / full) * w;

  const n = Math.max(8, Math.floor((w - x0) / 8));
  const slices = Array.from({ length: n }, (_, i) =>
    trend.slice(Math.floor((i * trend.length) / n), Math.floor(((i + 1) * trend.length) / n)).map((r) => r[kh]).filter((v) => v != null));
  const hr = slices.flat();
  if (hr.length) {
    const y = scale(hr, 40, 5, split - 5), bw = Math.min(5, ((w - x0) / n) * 0.64);
    ctx.lineCap = "round";
    ctx.lineWidth = bw;
    slices.forEach((s, i) => {
      if (!s.length) return;
      const x = x0 + ((i + 0.5) * (w - x0)) / n, a = y(Math.max(...s)), b = y(Math.min(...s));
      ctx.beginPath();
      ctx.strokeStyle = i === n - 1 ? VIOLET : LILAC;
      ctx.moveTo(x, a);
      ctx.lineTo(x, Math.max(b, a + 0.1));
      ctx.stroke();
    });
  }
  const ox = trend.map((r) => r[ks]).filter((v) => v != null);
  if (ox.length > 1) {
    const y = scale(ox, 10, split + 3, h - 3);
    ctx.beginPath();
    let pen = false;
    trend.forEach((r, i) => {
      if (r[ks] == null) { pen = false; return; }
      const x = x0 + (i / (trend.length - 1)) * (w - x0 - 1);
      if (pen) ctx.lineTo(x, y(r[ks])); else ctx.moveTo(x, y(r[ks]));
      pen = true;
    });
    ctx.strokeStyle = INK;
    ctx.lineWidth = 1.5;
    ctx.lineJoin = "round";
    ctx.stroke();
  }
}

const acuity = (pid) => {
  const p = state.patients.get(pid), ep = topEpisode(pid);
  return (ep ? (SEV_RANK[ep.severity_name] || 0) * 100 : 0) + (p?.latest?.news2 || 0) * 5 + (p?.latest?.risk || 0) * 10;
};
const bedOf = (pid) => state.patients.get(pid)?.meta?.bed || pid;
const byBed = () => [...state.patients.keys()].sort((a, b) => bedOf(a).localeCompare(bedOf(b)));

function matches(pid) {
  const q = state.query.trim().toLowerCase().replace(/^bed\s*/, "");
  if (!q) return true;
  const m = state.patients.get(pid)?.meta || {};
  if (/^\d+$/.test(q)) return Number(bedNo(m.bed)) === Number(q);
  return `${m.bed} ${m.condition} ${pid} ${m.on_oxygen ? "oxygen o2" : ""}`.toLowerCase().includes(q);
}

function arrangeGrid() {
  const pids = byBed();
  if (state.sort === "acuity") pids.sort((a, b) => acuity(b) - acuity(a));
  const visible = pids.filter((pid) => matches(pid) && (!state.onlyAlerting || activeFor(pid).length));
  const key = `${visible.join(",")}|${state.query}|${state.onlyAlerting}`;
  if (key === state.order) return;
  state.order = key;
  const grid = $("#grid"), shown = new Set(visible);
  for (const pid of pids) state.tiles.get(pid)?.el.classList.toggle("hidden", !shown.has(pid));
  for (const pid of visible) { const t = state.tiles.get(pid); if (t) grid.appendChild(t.el); }
  $("#grid-empty")?.remove();
  if (!visible.length && pids.length) {
    const none = document.createElement("div");
    none.id = "grid-empty";
    none.className = "none";
    const b = document.createElement("b");
    b.textContent = state.query ? `No bed matches “${state.query}”` : "No bed has an active alert";
    none.append(b, state.query ? "Try a bed number, a condition or a patient code." : "Switch the filter off to see every bed.");
    grid.appendChild(none);
  }
  for (const pid of visible) updateTile(pid); // canvases need a size, so draw once they are visible
}

// ---------------------------------------------------------------- overview

const BANDS = [["low", "Low", "0 to 4"], ["low-medium", "Low-medium", "a single 3"], ["medium", "Medium", "5 to 6"], ["high", "High", "7 or more"]];
const bySeverity = (a, b) => !!a.acknowledged - !!b.acknowledged || (SEV_RANK[b.severity_name] || 0) - (SEV_RANK[a.severity_name] || 0) || b.raised_ts - a.raised_ts;
const activeEpisodes = () => [...state.episodes.values()].filter((e) => e.status === "active").sort(bySeverity);

const globe = new Globe($("#globe"));
function renderGlobe() {
  const pids = byBed();
  globe.arrange(pids.map((pid) => ({ pid, no: bedNo(bedOf(pid)) })), innerWidth > 1180 ? $$("#floats .card") : []);
  for (const pid of pids) {
    const p = state.patients.get(pid), score = p.latest?.news2, ep = topEpisode(pid), severity = ep?.severity_name || "";
    globe.update(pid, {
      score, severity, acknowledged: !!ep?.acknowledged,
      label: `Bed ${bedNo(bedOf(pid))}, NEWS2 ${score ?? "unknown"}${ep ? `, ${severity} alert: ${cap(ep.category)}` : ", no alert"}`,
    });
  }
}

function globeTip(e) {
  const g = e.target.closest?.(".bed");
  if (!g) { hideTip(); return; }
  const p = state.patients.get(g.dataset.pid) || {}, L = p.latest || {}, ep = topEpisode(g.dataset.pid), r = $(".mark", g).getBoundingClientRect();
  showTip(r.left + r.width / 2, r.top, `Bed ${bedNo(p.meta?.bed)}, NEWS2 ${L.news2 ?? "–"}`, [
    conditionName(p.meta?.condition),
    `Heart rate ${fmt(L.hr)}, SpO₂ ${fmt(L.spo2)}%`,
    ep ? `${cap(ep.severity_name)} alert: ${cap(ep.category)}` : "No active alert",
  ]);
}

function renderBands(latest) {
  const total = Math.max(1, latest.length), n = Object.fromEntries(BANDS.map(([k]) => [k, 0]));
  for (const l of latest) n[l.news2_band in n ? l.news2_band : "low"] += 1;
  setHtml($("#band-bar"), BANDS.filter(([k]) => n[k]).map(([k]) => `<i class="${k}" style="flex:${n[k]} 1 0"></i>`).join(""));
  setHtml($("#bands"), BANDS.map(([k, label, range]) => `<div class="band ${k}"><i></i><span>${label}<small>${range}</small></span><span>${n[k]}</span><b>${Math.round((100 * n[k]) / total)}%</b></div>`).join(""));
}

function renderUrgent() {
  const seen = new Set(), top = activeEpisodes().filter((e) => !seen.has(e.patient_id) && seen.add(e.patient_id)).slice(0, 3);
  setHtml($("#urgent"), top.map((e) => `<button class="u ${esc(e.severity_name || "low")}" data-pid="${esc(e.patient_id)}" aria-label="Open bed ${esc(bedNo(e.bed))}">
      <i>${esc(bedNo(e.bed))}</i><span><b>${esc(cap(e.category))}</b><small>${newsTag(e.patient_id)}, ${agoTag(e.raised_ts)}</small></span></button>`).join("")
    || '<p class="calm"><b>No active alerts</b>New ones appear here as soon as they are raised.</p>');
}

// Bedside-limit alarms above the line, VitalWatch alerts below it, both on the same scale.
const BURDEN_SLOTS = 18;
function renderBurden() {
  const s = state.stats, base = s.burden_bucket_s || 120, size = base * state.burdenStep, sums = new Map();
  for (const [ts, naive, raised] of s.burden || []) {
    const k = Math.floor(ts / size) * size, v = sums.get(k) || [0, 0];
    sums.set(k, [v[0] + naive, v[1] + raised]);
  }
  $("#b-raised").textContent = count(s.alerts_raised);
  $("#b-naive").textContent = count(s.naive_alarms);
  $("#avoid-pct").textContent = s.suppressed_pct == null ? "–" : `${Math.max(0, Math.round(s.suppressed_pct))}%`;
  const box = $("#burden"), W = Math.round(box.clientWidth);
  if (!W || !s.sim_now) return;
  const plot = Math.round(Math.max(52, Math.min(92, innerHeight * 0.095))), H = plot + 15, slot = W / BURDEN_SLOTS, bw = Math.min(7, slot * 0.5);
  const last = Math.floor(s.sim_now / size) * size;
  const keys = Array.from({ length: BURDEN_SLOTS }, (_, i) => last - (BURDEN_SLOTS - 1 - i) * size);
  const most = (j) => Math.max(0, ...keys.map((k) => sums.get(k)?.[j] || 0));
  const up = Math.max(4, most(0)), down = Math.max(most(1), up * 0.2), unit = (plot - 4) / (up + down), zero = up * unit;
  const svg = keys.map((k, i) => {
    const v = sums.get(k), x = ((i + 0.5) * slot - bw / 2).toFixed(1);
    const bar = (cls, y, h) => `<rect class="${cls}" x="${x}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="${Math.min(bw / 2, h / 2).toFixed(1)}"/>`;
    if (!v) return bar("idle", zero - 2, 6);
    const a = v[0] ? Math.max(3, v[0] * unit) : 0, b = v[1] ? Math.max(3, v[1] * unit) : 0;
    return `<g data-ts="${k}" data-naive="${v[0]}" data-raised="${v[1]}"><rect class="area" x="${(i * slot).toFixed(1)}" y="0" width="${slot.toFixed(1)}" height="${plot}" rx="4"/>${a || b ? "" : bar("idle", zero - 2, 6)}${a ? bar("up", zero - a, a) : ""}${b ? bar("down", zero + 2, b) : ""}</g>`;
  }).join("");
  setHtml(box, `<svg viewBox="0 0 ${W} ${H}" height="${H}" role="img" aria-label="Alarms per period since ${clock(keys[0], false)}: ${count(s.naive_alarms)} from bedside limits and ${count(s.alerts_raised)} from VitalWatch in total">${svg}
    <text x="0" y="${H - 1}">${clock(keys[0], false)}</text><text x="${W}" y="${H - 1}" text-anchor="end">${clock(s.sim_now, false)}</text></svg>`);
}

function burdenTip(e) {
  const g = e.target.closest?.("#burden g");
  if (!g) { hideTip(); return; }
  const r = g.getBoundingClientRect(), d = g.dataset;
  showTip(r.left + r.width / 2, r.top, `From ${clock(Number(d.ts), false)}`, [plural(d.naive, "bedside alarm"), plural(d.raised, "VitalWatch alert")]);
}

// Ward NEWS2 over the last 15 minutes in half-minute steps, worked out from the readings behind the bed cards.
function wardTrend() {
  const kt = idx("ts"), kn = idx("news2"), step = 30, n = 30, now = state.stats.sim_now;
  if (kn < 0 || !now) return [];
  const start = (Math.floor(now / step) + 1 - n) * step, bins = Array.from({ length: n }, () => new Map());
  for (const [pid, p] of state.patients) {
    for (const row of p.trend) {
      const i = Math.floor((row[kt] - start) / step);
      if (row[kn] != null && i >= 0 && i < n) bins[i].set(pid, row[kn]);
    }
  }
  return bins.map((m, i) => {
    if (m.size < state.patients.size / 2) return null;
    const top = [...m].reduce((a, b) => (b[1] > a[1] ? b : a));
    return { i, ts: start + i * step, avg: [...m.values()].reduce((a, b) => a + b, 0) / m.size, max: top[1], bed: bedNo(bedOf(top[0])) };
  }).filter(Boolean);
}

// smooth line that goes through every point and never overshoots between two of them
function smoothPath(pts) {
  const n = pts.length, dx = [], m = [], t = [];
  for (let i = 0; i < n - 1; i++) { dx[i] = pts[i + 1][0] - pts[i][0]; m[i] = (pts[i + 1][1] - pts[i][1]) / dx[i]; }
  for (let i = 0; i < n; i++) t[i] = i === 0 ? m[0] : i === n - 1 ? m[n - 2] : m[i - 1] * m[i] <= 0 ? 0 : (2 * m[i - 1] * m[i]) / (m[i - 1] + m[i]);
  let d = `M${pts[0][0].toFixed(1)},${pts[0][1].toFixed(1)}`;
  for (let i = 0; i < n - 1; i++) {
    const h = dx[i] / 3;
    d += `C${[pts[i][0] + h, pts[i][1] + t[i] * h, pts[i + 1][0] - h, pts[i + 1][1] - t[i + 1] * h, pts[i + 1][0], pts[i + 1][1]].map((v) => v.toFixed(1)).join(",")}`;
  }
  return d;
}

const TREND = { H: 62, top: 4, bottom: 5, n: 30 };
function renderTrend() {
  const data = wardTrend(), last = data[data.length - 1], box = $("#trend"), W = Math.round(box.clientWidth);
  state.trend = data;
  $("#m-news").textContent = last ? last.avg.toFixed(1) : "–";
  $("#m-max").textContent = last ? `Highest bed, ${last.max}` : "Highest bed";
  if (!W) return;
  if (data.length < 2) { setHtml(box, '<p class="muted">Collecting the first minutes.</p>'); return; }
  const top = Math.max(7, ...data.map((d) => d.max));
  const x = (d) => 2 + (d.i / (TREND.n - 1)) * (W - 4), y = (v) => TREND.top + (1 - v / top) * (TREND.H - TREND.top - TREND.bottom);
  const line = (k, color) => `<path d="${smoothPath(data.map((d) => [x(d), y(d[k])]))}" stroke="${color}" stroke-width="2"/>`;
  const at = state.trendAt == null ? null : data.reduce((a, b) => (Math.abs(b.i - state.trendAt) < Math.abs(a.i - state.trendAt) ? b : a));
  const cross = at ? `<line class="cross" x1="${x(at)}" x2="${x(at)}" y1="0" y2="${TREND.H}"/><circle cx="${x(at)}" cy="${y(at.max)}" r="4" fill="${AMBER}" stroke="#fff" stroke-width="2"/><circle cx="${x(at)}" cy="${y(at.avg)}" r="4" fill="${VIOLET}" stroke="#fff" stroke-width="2"/>` : "";
  setHtml(box, `<svg viewBox="0 0 ${W} ${TREND.H}" role="img" aria-label="NEWS2 over the last 15 minutes: ward average now ${last.avg.toFixed(1)}, highest bed ${last.max}"><line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="#e3e2f2"/>${line("max", AMBER)}${line("avg", VIOLET)}${cross}</svg>`);
  if (at) {
    const r = box.getBoundingClientRect();
    showTip(r.left + x(at), r.top, `Average ${at.avg.toFixed(1)}`, [`Highest ${at.max}, bed ${at.bed}`, clock(at.ts, false)]);
  }
}

function trendHover(e) {
  const r = $("#trend").getBoundingClientRect();
  state.trendAt = e.type === "pointerleave" || !state.trend?.length ? null : ((e.clientX - r.left) / r.width) * (TREND.n - 1);
  if (state.trendAt == null) hideTip();
  renderTrend();
}

function renderSeen() {
  const s = state.stats, active = s.active_alerts || 0, seen = active - (s.unacknowledged || 0), share = active ? seen / active : 0, len = 2 * Math.PI * 33;
  $("#k-seen").textContent = active ? `${seen} of ${active}` : "All clear";
  $("#k-seen-sub").textContent = active ? "active alerts acknowledged" : "no alert is waiting";
  setHtml($("#seen-ring"), `<svg viewBox="0 0 74 74" aria-hidden="true"><circle cx="37" cy="37" r="33"/>${share ? `<circle class="on" cx="37" cy="37" r="33" transform="rotate(-90 37 37)" stroke-dasharray="${(len * share).toFixed(1)} ${len.toFixed(1)}"/>` : ""}
    <text x="37" y="43.5" text-anchor="middle">${active ? `${Math.round(100 * share)}<tspan font-size="11" dy="-5">%</tspan>` : "–"}</text></svg>`);
}

function renderOverview() {
  const s = state.stats, latest = [...state.patients.values()].map((p) => p.latest).filter(Boolean);
  const attention = new Set(activeEpisodes().map((e) => e.patient_id)).size, ward = latest[0]?.ward || "W1";
  $("#beds-sub").textContent = !latest.length ? "Waiting for the first readings" : attention
    ? `${plural(attention, "patient")} of ${s.patients} ${attention === 1 ? "needs" : "need"} attention`
    : `All ${s.patients} patients are stable`;
  $("#ward-code").textContent = ward;
  const badge = $("#bell-badge");
  badge.textContent = s.unacknowledged || "";
  badge.classList.toggle("hidden", !s.unacknowledged);
  $("#bell").setAttribute("aria-label", `Show active alerts, ${s.unacknowledged || 0} not acknowledged`);
  if (state.view !== "ward") return;

  $("#ward-name").textContent = `Ward ${ward}`;
  $("#clock").textContent = clock(s.sim_now);
  $("#today").textContent = s.sim_now ? new Date(s.sim_now * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" }) : "";
  $("#k-readings").textContent = count(s.readings);
  $("#k-rate").textContent = s.readings_per_s ? `${fmt(s.readings_per_s)} per second` : "";
  const speed = (id, p50, p95) => {
    setHtml($(`#k-${id}`), p50 == null ? "–" : `${fmt(p50)}<u>ms</u>`);
    $(`#k-${id}2`).textContent = p95 == null ? "Nothing measured yet" : `95% arrive within ${fmt(p95)} ms`;
  };
  speed("lat", s.latency_alert_p50_ms, s.latency_alert_p95_ms);
  speed("rlat", s.latency_reading_p50_ms, s.latency_reading_p95_ms);

  $("#k-active").textContent = s.active_alerts ?? "–";
  $("#k-beds").textContent = attention ? `In ${attention} of ${s.patients} beds` : "Every bed is clear";
  $("#k-unack").textContent = `${s.unacknowledged} new`;
  $("#k-unack").classList.toggle("hidden", !s.unacknowledged);
  const sev = s.active_by_severity || {};
  setHtml($("#k-sev"), ["high", "medium", "low"].map((k) => `<div class="sev ${k}"><span>${cap(k)}</span><b>${sev[k] || 0}</b><div class="bar"><i style="width:${Math.round((100 * (sev[k] || 0)) / Math.max(1, s.active_alerts))}%"></i></div></div>`).join(""));

  renderBands(latest);
  renderUrgent();
  renderBurden();
  renderTrend();
  renderSeen();
  renderGlobe(); // last: it makes room for the cards that float over it
}

// ------------------------------------------------------------------ alerts

function indexEpisodes() {
  state.byPatient = new Map();
  for (const e of state.episodes.values()) {
    if (!state.byPatient.has(e.patient_id)) state.byPatient.set(e.patient_id, []);
    state.byPatient.get(e.patient_id).push(e);
  }
}

function alertCard(e, transition = false) {
  const sev = e.severity_name || "low", resolved = e.status === "resolved";
  const chip = resolved ? '<span class="chip soft">Resolved</span>' : `<span class="chip ${esc(sev)}">${esc(cap(transition ? `${e.status}, ${sev}` : sev))}</span>`;
  const reasons = (e.reasons || []).slice(0, 3).map((r) => `<li>${esc(cap(r))}</li>`).join("");
  let foot = "";
  if (e.acknowledged) foot = `<span>Seen by ${esc(e.acknowledged.by)}</span>`;
  else if (!transition && !resolved) foot = `<button class="pill main" data-ack="${esc(e.episode_id)}">Acknowledge</button>`;
  return `<article class="alert" data-pid="${esc(e.patient_id)}">
    <div class="a-top"><b>${esc(cap(e.category))}</b>${chip}</div>
    <div class="a-meta"><span>Bed ${esc(bedNo(e.bed))}${!transition && !resolved ? `, ${newsTag(e.patient_id)}` : e.news2 != null ? `, NEWS2 ${e.news2}` : ""}</span>${agoTag(transition ? e.ts : e.raised_ts ?? e.ts)}</div>
    ${reasons ? `<ul>${reasons}</ul>` : ""}${foot ? `<div class="a-foot">${foot}</div>` : ""}
  </article>`;
}

function renderFeed() {
  let html;
  if (state.feedMode === "active") {
    html = activeEpisodes().map((e) => alertCard(e)).join("") || '<div class="none"><b>No active alerts</b>New alerts appear here as soon as they are raised.</div>';
  } else {
    html = state.feed.slice(0, 120).map((a) => alertCard({ ...a, acknowledged: state.episodes.get(a.episode_id)?.acknowledged }, true)).join("")
      || '<div class="none"><b>Nothing logged yet</b>Every alert that is raised, escalated or resolved is listed here.</div>';
  }
  setHtml($("#feed-list"), html);
}

// --------------------------------------------------------------- live data

let retry = 1000;
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  const live = (on) => document.body.classList.toggle("live", on);
  ws.onopen = () => { live(true); $("#conn").textContent = "Connected"; retry = 1000; };
  ws.onclose = () => { live(false); $("#conn").textContent = "Connection lost, retrying. These values are not live."; setTimeout(connect, retry); retry = Math.min(retry * 2, 10000); };
  ws.onmessage = (ev) => handle(JSON.parse(ev.data));
}

function renderAll() {
  if (state.view === "beds") for (const pid of state.patients.keys()) updateTile(pid);
  arrangeGrid();
  renderFeed();
  renderOverview();
  refreshTags();
}

function handle(msg) {
  if (msg.type === "snapshot") {
    state.keys = msg.trend_keys;
    state.stats = msg.stats;
    state.patients = new Map(Object.entries(msg.patients));
    state.episodes = new Map(msg.episodes.map((e) => [e.episode_id, e]));
    state.feed = msg.feed;
    indexEpisodes();
    $("#grid").replaceChildren();
    state.tiles.clear();
    state.order = "";
    renderAll();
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
    renderAll();
  } else if (msg.type === "alert") {
    const a = msg.alert;
    state.episodes.set(msg.episode.episode_id, msg.episode);
    state.feed.unshift(a);
    if (state.feed.length > 300) state.feed.length = 300;
    indexEpisodes();
    updateTile(a.patient_id);
    renderFeed();
    if (a.status === "raised" && a.severity_name === "high") toast(`Bed ${bedNo(a.bed)}: ${cap(a.category)}`, cap((a.reasons || [])[0] || ""), ROSE);
    if (state.drawerPid === a.patient_id) loadDrawer();
  } else if (msg.type === "ack") {
    state.episodes.set(msg.episode.episode_id, msg.episode);
    indexEpisodes();
    updateTile(msg.episode.patient_id);
    renderFeed();
  }
}

function toast(title, body, color = VIOLET) {
  const el = document.createElement("div");
  el.className = "toast";
  el.style.setProperty("--tc", color);
  const b = document.createElement("b"), s = document.createElement("small");
  b.textContent = title;
  s.textContent = body;
  el.append(b, s);
  $("#toasts").append(el);
  while ($("#toasts").children.length > 3) $("#toasts").firstChild.remove();
  setTimeout(() => el.remove(), 6000);
}

// ----------------------------------------------------------- acknowledging

function openAck(eid) {
  const e = state.episodes.get(eid);
  if (!e) return;
  state.ackTarget = eid;
  $("#ack-what").textContent = `Bed ${bedNo(e.bed)}: ${cap(e.category)}, ${e.severity_name} severity, raised ${ago(e.raised_ts)}`;
  const f = $("#ack-form");
  f.by.value = store("vw-staff") || "";
  f.note.value = "";
  $("#ack-dialog").classList.remove("hidden");
  (f.by.value ? f.note : f.by).focus();
}
const closeAck = () => $("#ack-dialog").classList.add("hidden");

async function submitAck(ev) {
  ev.preventDefault();
  const f = ev.target, by = f.by.value.trim();
  if (!by) return;
  store("vw-staff", by);
  let r;
  try {
    r = await fetch(`/api/episodes/${encodeURIComponent(state.ackTarget)}/ack`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ by, note: f.note.value.trim() }),
    });
  } catch { r = { ok: false, status: 0 }; }
  if (!r.ok) { toast("The alert was not acknowledged", r.status ? `The server answered with ${r.status}. Try again.` : "No connection. Try again.", ROSE); return; }
  closeAck();
  const ep = await r.json();
  state.episodes.set(ep.episode_id, { ...state.episodes.get(ep.episode_id), ...ep });
  indexEpisodes();
  updateTile(ep.patient_id);
  renderFeed();
  toast("Alert acknowledged", `Bed ${bedNo(ep.bed)}: ${cap(ep.category)}, seen by ${by}`);
  if (state.drawerPid) loadDrawer();
}

// ----------------------------------------------------------- patient panel

function openDrawer(pid) {
  hideTip();
  state.drawerFrom = document.activeElement;
  state.drawerPid = pid;
  $("#drawer").classList.remove("hidden");
  $("#drawer").setAttribute("aria-hidden", "false");
  $(".drawer-panel").scrollTop = 0;
  $(".drawer-head [data-close]").focus({ preventScroll: true });
  loadDrawer();
}

function closeDrawer() {
  if (!state.drawerPid) return;
  hideTip();
  state.drawerPid = null;
  $("#drawer").classList.add("hidden");
  $("#drawer").setAttribute("aria-hidden", "true");
  state.drawerFrom?.focus?.({ preventScroll: true });
}

async function loadDrawer() {
  const pid = state.drawerPid;
  if (!pid) return;
  const r = await fetch(`/api/patients/${encodeURIComponent(pid)}/history?minutes=${state.drawerMin}`).catch(() => null);
  if (!r?.ok || state.drawerPid !== pid) return;
  const data = await r.json();
  const p = state.patients.get(pid) || {}, m = p.meta || data.patient || {}, L = p.latest || {}, base = m.baseline || {};
  const scale2 = m.spo2_scale === 2;
  $("#d-title").textContent = `Bed ${bedNo(m.bed)}`;
  $("#d-sub").textContent = [conditionName(m.condition), m.age_band && `age ${m.age_band}`, pid, m.on_oxygen && "on supplemental O₂", scale2 && "SpO₂ scale 2, target 88 to 92%"].filter(Boolean).join(", ");
  const band = L.news2_band || "low", risk = L.risk == null ? null : Math.round(L.risk * 100);
  $("#d-news").textContent = L.news2 ?? "–";
  $("#d-band").textContent = `${cap(band)} risk`;
  $("#d-band").className = `chip ${band}`;
  $("#d-risk").textContent = risk == null ? "n/a" : `${risk}%`;
  $("#d-risk-bar").style.width = `${risk || 0}%`;

  const map = meanPressure(L);
  const rows = [
    ["Heart rate", fmt(L.hr), "bpm", fmt(base.hr), flag("hr", L.hr)],
    ["SpO₂", fmt(L.spo2), "%", fmt(base.spo2), flag("spo2", L.spo2, scale2)],
    ["Respiratory rate", fmt(L.rr), "/min", fmt(base.rr), flag("rr", L.rr)],
    ["Temperature", fmt(L.temp, 1), "°C", fmt(base.temp, 1), flag("temp", L.temp)],
    ["Blood pressure", L.sbp == null ? "–" : `${fmt(L.sbp)}/${fmt(L.dbp)}`, "mmHg", `${fmt(base.sbp)}/${fmt(base.dbp)}`, flag("sbp", L.sbp)],
    ["Mean pressure", fmt(map), "mmHg", fmt(meanPressure(base)), map != null && map < 65 ? "crit" : ""],
  ];
  setHtml($("#d-now"), rows.map(([label, v, unit, usual, cls]) => `<div class="row ${cls}"><span>${label}</span><small>Usually ${usual}</small><b>${v}<u>${unit}</u></b></div>`).join(""));

  const spans = new Map();
  for (const a of data.alerts) {
    const s = spans.get(a.episode_id) || { start: a.onset_ts, end: null, sev: a.severity_name };
    if (a.status === "resolved") s.end = a.ts; else s.sev = a.severity_name;
    spans.set(a.episode_id, s);
  }
  const spanList = worstSpans([...spans.values()].map((s) => ({ ...s, end: s.end ?? data.now })));
  const key = [["#e2dffb", "Normal range"]];
  if (spanList.some((s) => s.sev === "high")) key.push(["#fae2e8", "High alert active"]);
  if (spanList.some((s) => s.sev !== "high")) key.push(["#fcebd5", "Medium alert active"]);
  setHtml($("#d-key"), key.map(([c, label]) => `<span><i style="background:${c}"></i>${label}</span>`).join(""));
  const box = $("#d-charts"), single = getComputedStyle(box).gridTemplateColumns.split(" ").length === 1;
  const full = box.clientWidth - 28, half = single ? full : (box.clientWidth - 10) / 2 - 28;
  state.charts = [
    { keys: ["hr"], title: "Heart rate", unit: "bpm", normal: NORMAL.hr, W: full, ticks: single ? 3 : 6 },
    { keys: ["spo2"], title: "SpO₂", unit: "%", normal: scale2 ? [88, 92] : NORMAL.spo2, max: 100, W: half },
    { keys: ["rr"], title: "Respiratory rate", unit: "/min", normal: NORMAL.rr, W: half },
    { keys: ["sbp", "dbp"], names: ["Systolic", "Diastolic"], title: "Blood pressure", unit: "mmHg", W: half },
    { keys: ["temp"], title: "Temperature", unit: "°C", normal: NORMAL.temp, digits: 1, W: half },
  ].map((c) => ({ ...c, points: data.points, since: data.since, now: data.now }));
  hideTip();
  setHtml(box, state.charts.map((c, i) => chart(c, i, spanList)).join(""));

  const eps = [...state.episodes.values()].filter((e) => e.patient_id === pid).sort((a, b) => b.last_ts - a.last_ts);
  setHtml($("#d-alerts"), eps.map((e) => alertCard(e)).join("") || '<div class="none"><b>No alerts for this patient</b>Nothing has been raised since the dashboard started.</div>');
}

// Alerts overlap, so each moment is shaded once, in the colour of the worst alert active at that time.
function worstSpans(spans) {
  const cuts = [...new Set(spans.flatMap((s) => [s.start, s.end]))].sort((a, b) => a - b), out = [];
  for (let i = 0; i + 1 < cuts.length; i++) {
    const on = spans.filter((s) => s.start <= cuts[i] && s.end >= cuts[i + 1]);
    if (!on.length) continue;
    const sev = on.some((s) => s.sev === "high") ? "high" : "medium", prev = out[out.length - 1];
    if (prev && prev.sev === sev && prev.end === cuts[i]) prev.end = cuts[i + 1];
    else out.push({ start: cuts[i], end: cuts[i + 1], sev });
  }
  return out;
}

const PLOT = { H: 128, l: 34, r: 4, t: 8, b: 20 };
const LINE = [VIOLET, AMBER];

function chart(c, i, spans) {
  const { H, l, r, t, b } = PLOT, W = Math.max(200, Math.round(c.W)), d = c.digits || 0;
  const vals = c.points.flatMap((p) => c.keys.map((k) => p[k])).filter((v) => v != null);
  const last = [...c.points].reverse().find((p) => c.keys.some((k) => p[k] != null)) || {};
  const keys = c.names ? `<div class="keys">${c.names.map((n, j) => `<span><i style="background:${LINE[j]}"></i>${n}</span>`).join("")}</div>` : "";
  const head = `<header><h2>${c.title}</h2>${keys}<b>${c.keys.map((k) => fmt(last[k], d)).join("/")}<u>${c.unit}</u></b></header>`;
  if (vals.length < 2) return `<section class="card chart">${head}<p class="muted">Not enough readings in this period yet.</p></section>`;
  let lo = Math.min(...vals, c.normal?.[0] ?? Infinity), hi = Math.max(...vals, c.normal?.[1] ?? -Infinity);
  const ends = [lo, (lo + hi) / 2, hi], pad = (hi - lo) * 0.08 || 1;
  lo -= pad;
  hi = c.max ? Math.min(c.max + 0.5, hi + pad) : hi + pad;
  c.xs = (ts) => l + ((ts - c.since) / Math.max(c.now - c.since, 1)) * (W - l - r);
  c.ys = (v) => t + (1 - (v - lo) / (hi - lo)) * (H - t - b);
  c.width = W;
  let svg = "";
  if (c.normal) svg += `<rect x="${l}" y="${c.ys(c.normal[1]).toFixed(1)}" width="${W - l - r}" height="${(c.ys(c.normal[0]) - c.ys(c.normal[1])).toFixed(1)}" rx="4" fill="#e2dffb"><title>Normal range ${c.normal[0]} to ${c.normal[1]}</title></rect>`;
  for (const s of spans) {
    const x0 = Math.max(l, c.xs(s.start)), x1 = Math.min(W - r, c.xs(s.end));
    if (x1 > x0) svg += `<rect x="${x0.toFixed(1)}" y="${t}" width="${(x1 - x0).toFixed(1)}" height="${H - t - b}" fill="${s.sev === "high" ? ROSE : AMBER}" opacity="${s.sev === "high" ? 0.14 : 0.2}"/>`;
  }
  for (const v of ends) svg += `<text x="${l - 7}" y="${(c.ys(v) + 3.5).toFixed(1)}" text-anchor="end">${fmt(v, d)}</text>`;
  c.keys.forEach((k, j) => {
    let path = "", pen = false;
    for (const p of c.points) {
      if (p[k] == null) { pen = false; continue; }
      path += `${pen ? "L" : "M"}${c.xs(p.ts).toFixed(1)},${c.ys(p[k]).toFixed(1)}`;
      pen = true;
    }
    svg += `<path d="${path}" fill="none" stroke="${LINE[j]}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  });
  const ticks = c.ticks || 3;
  for (let j = 0; j <= ticks; j++) {
    const ts = c.since + ((c.now - c.since) * j) / ticks;
    svg += `<text x="${c.xs(ts).toFixed(1)}" y="${H - 3}" text-anchor="${j === 0 ? "start" : j === ticks ? "end" : "middle"}">${clock(ts, false)}</text>`;
  }
  svg += `<line class="cross" y1="${t}" y2="${H - b}" stroke="${INK}" stroke-width="1" visibility="hidden"/>`;
  return `<section class="card chart">${head}<svg data-chart="${i}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${c.title}, latest ${c.keys.map((k) => fmt(last[k], d)).join(" over ")} ${c.unit}">${svg}</svg></section>`;
}

function chartHover(e) {
  const svg = e.target.closest?.("svg[data-chart]");
  for (const line of $$("#d-charts .cross")) if (line.ownerSVGElement !== svg) line.setAttribute("visibility", "hidden");
  if (!svg) { hideTip(); return; }
  const c = state.charts[Number(svg.dataset.chart)], box = svg.getBoundingClientRect();
  const x = ((e.clientX - box.left) / box.width) * c.width;
  let best = null;
  for (const p of c.points) if (c.keys.some((k) => p[k] != null) && (!best || Math.abs(c.xs(p.ts) - x) < Math.abs(c.xs(best.ts) - x))) best = p;
  if (!best) return;
  const px = c.xs(best.ts), line = $(".cross", svg);
  line.setAttribute("x1", px);
  line.setAttribute("x2", px);
  line.setAttribute("visibility", "visible");
  showTip(box.left + (px / c.width) * box.width, box.top, `${c.keys.map((k) => fmt(best[k], c.digits || 0)).join("/")} ${c.unit}`, [`${c.title} at ${clock(best.ts)}`]);
}

// -------------------------------------------------------------- evaluation

const DETECTORS = {
  threshold: ["Bedside limits", "One reading past a monitor limit, as on most wards today"],
  rules: ["Windowed rules", "60 s and 5 min windows, persistence, signal quality, NEWS2"],
  baseline: ["Personal baseline", "Lasting drift away from the patient’s own normal"],
  iforest: ["Isolation Forest", "Unsupervised, trained on normal readings only"],
  ml: ["Trained model", "Gradient-boosted trees on 89 streaming features"],
  hybrid: ["Hybrid (deployed)", "Rules say what is wrong, the model says whether to believe it"],
};
const minutes = (s) => `${fmt(s / 60, 1)} min`;

async function loadEval() {
  const body = $("#eval-body");
  let ev, mo;
  try {
    [ev, mo] = await Promise.all(["/api/evaluation", "/api/model"].map((u) => fetch(u).then((r) => r.json())));
  } catch {
    body.innerHTML = '<div class="none"><b>The evaluation could not be loaded</b>Check that the server is running, then open this page again.</div>';
    return;
  }
  if (!ev.available) {
    body.innerHTML = '<div class="none"><b>No evaluation yet</b>Run <code>vitalwatch evaluate</code> to score every detector on the test ward.</div>';
    return;
  }
  const rows = ev.detectors, by = Object.fromEntries(rows.map((r) => [r.detector, r]));
  const ours = by[ev.primary] || rows[rows.length - 1], base = by.threshold, c = ev.cohort, lat = ev.latency || {};
  const most = (k) => Math.max(...rows.map((r) => r[k] || 0));
  const fewer = base?.false_alarms_per_patient_day ? 100 * (1 - ours.false_alarms_per_patient_day / base.false_alarms_per_patient_day) : null;
  const cell = (text, v, max) => `<span class="cell">${text}<i style="width:${Math.round((84 * (v || 0)) / (max || 1))}px"></i></span>`;

  body.innerHTML = `
    <div class="kpis">
      <div class="card kpi deep"><span>Fewer false alarms</span><b>${fmt(fewer, 1)}<u>%</u></b><small>${fmt(base?.false_alarms_per_patient_day, 1)} down to ${fmt(ours.false_alarms_per_patient_day, 2)} per patient-day</small></div>
      <div class="card kpi"><span>Events detected</span><b>${fmt(100 * ours.recall, 0)}<u>%</u></b><small>${ours.detected} of ${ours.events}, ${ours.missed} missed</small></div>
      <div class="card kpi"><span>Median delay</span><b>${fmt(ours.delay_median_s / 60, 1)}<u>min</u></b><small>From onset. 90% within ${minutes(ours.delay_p90_s)}</small></div>
      <div class="card kpi"><span>Alerts that were real</span><b>${fmt(100 * ours.ppv, 1)}<u>%</u></b><small>Bedside limits: ${fmt(100 * (base?.ppv || 0), 1)}%</small></div>
    </div>
    <section class="card scroll-x"><h2>Detector comparison</h2>
      <table class="table"><thead><tr><th>Detector</th><th class="txt">How it decides</th><th>Detected</th><th>Missed</th><th>Alerts that were real</th><th>False alarms per patient-day</th><th>Median delay</th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="${r.detector === ev.primary ? "ours" : ""}"><td>${esc(DETECTORS[r.detector]?.[0] || r.detector)}</td><td class="txt">${esc(DETECTORS[r.detector]?.[1] || "")}</td>
        <td>${fmt(100 * r.recall, 1)}%</td><td>${r.missed}</td><td>${fmt(100 * (r.ppv || 0), 1)}%</td>
        <td>${cell(fmt(r.false_alarms_per_patient_day, 2), r.false_alarms_per_patient_day, most("false_alarms_per_patient_day"))}</td>
        <td>${cell(minutes(r.delay_median_s), r.delay_median_s, most("delay_median_s"))}</td></tr>`).join("")}
      </tbody></table></section>
    <div class="two">
      <section class="card"><h2>Test ward</h2><ul class="facts">
        <li><span>Patients and duration</span><b>${c.patients} for ${c.hours} h</b></li>
        <li><span>Readings scored</span><b>${c.readings.toLocaleString("en-GB")}</b></li>
        <li><span>Clinical events</span><b>${c.events}</b></li>
        <li><span>Sensor faults and harmless episodes</span><b>${c.artifacts.toLocaleString("en-GB")}</b></li>
        <li><span>Processing time per reading, all six detectors</span><b>${fmt(lat.mean_us_per_reading)} µs</b></li></ul></section>
      <section class="card"><h2>Trained model</h2>${mo.available ? `<ul class="facts">
        <li><span>Gradient-boosted trees</span><b>${mo.gbm.iterations} iterations</b></li>
        <li><span>Validation AUROC</span><b>${fmt(mo.reading_level.gbm_auroc, 3)}</b></li>
        <li><span>Validation AUPRC</span><b>${fmt(mo.reading_level.gbm_auprc, 3)}</b></li>
        <li><span>Isolation Forest AUROC, for comparison</span><b>${fmt(mo.reading_level.iforest_auroc, 3)}</b></li>
        <li><span>Most useful features</span><b>${mo.feature_importance.slice(0, 2).map((f) => `<code>${esc(f.feature)}</code>`).join(", ")}</b></li></ul>` : '<p class="muted">No model has been trained. Run <code>vitalwatch train</code>.</p>'}</section>
    </div>
    ${ev.figures?.length ? `<div class="figs">${ev.figures.map((f) => `<figure class="card"><img src="/figures/${esc(f.file)}" alt="${esc(f.caption)}"><figcaption>${esc(f.caption)}</figcaption></figure>`).join("")}</div>` : ""}`;
  state.evalLoaded = true;
}

async function loadAudit() {
  const rows = await fetch("/api/audit").then((r) => r.json()).catch(() => null);
  $("#audit-table tbody").innerHTML = !rows ? '<tr><td colspan="6" class="txt">The audit trail could not be loaded. Open this page again to retry.</td></tr>'
    : rows.map((a) => `<tr><td>${new Date(a.ts * 1000).toLocaleString("en-GB")}</td><td>${esc(a.actor)}</td><td>${esc(cap(a.action))}</td><td>${esc(a.patient_id)}</td><td><code>${esc(a.episode_id.slice(0, 8))}</code></td><td class="txt">${esc(a.note || "No note")}</td></tr>`).join("")
      || '<tr><td colspan="6" class="txt">Nothing has been acknowledged yet. Acknowledge an alert on the ward page and it is recorded here.</td></tr>';
}

// -------------------------------------------------------------- navigation

function show(view) {
  if (!VIEWS.includes(view)) return;
  hideTip();
  state.view = view;
  for (const b of $$(".nav[data-view]")) { b.classList.toggle("active", b.dataset.view === view); b.setAttribute("aria-current", b.dataset.view === view ? "page" : "false"); }
  for (const v of VIEWS) $(`#view-${v}`).classList.toggle("hidden", v !== view);
  $("#panel").scrollTop = 0;
  if (view === "eval" && !state.evalLoaded) loadEval();
  if (view === "audit") loadAudit();
  if ((view === "ward" || view === "beds") && state.keys.length) { state.order = ""; renderAll(); }
}

// #view=beds, #view=eval or #view=audit opens that page, #patient=PT-XXXX opens a patient, #patient=top the most acute one
let hashApplied = false;
function applyHash() {
  if (hashApplied) return;
  hashApplied = true;
  let pid = new URLSearchParams(location.hash.slice(1)).get("patient");
  if (pid === "top") pid = [...state.patients.keys()].sort((a, b) => acuity(b) - acuity(a))[0];
  if (pid && state.patients.has(pid)) openDrawer(pid);
}

function segmented(id, attr, apply) {
  const buttons = $$(`#${id} button`);
  const sync = (on) => buttons.forEach((x) => { x.classList.toggle("on", x === on); x.setAttribute("aria-pressed", x === on); });
  sync(buttons.find((b) => b.classList.contains("on")));
  buttons.forEach((b) => b.addEventListener("click", () => { sync(b); apply(b.dataset[attr]); }));
}

function wire() {
  $$(".nav[data-view]").forEach((b) => b.addEventListener("click", () => show(b.dataset.view)));
  $$("[data-goto]").forEach((b) => b.addEventListener("click", () => show(b.dataset.goto)));
  segmented("sort", "sort", (v) => { state.sort = v; arrangeGrid(); });
  segmented("feed-mode", "feed", (v) => { state.feedMode = v; renderFeed(); refreshTags(); });
  segmented("d-range", "min", (v) => { state.drawerMin = Number(v); loadDrawer(); });
  $("#only-alerting").addEventListener("change", (e) => { state.onlyAlerting = e.target.checked; arrangeGrid(); });
  $("#search").addEventListener("input", (e) => { state.query = e.target.value; arrangeGrid(); });
  $("#search").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const hit = byBed().filter(matches);
    if (hit.length === 1) openDrawer(hit[0]);
  });
  $("#bell").addEventListener("click", () => {
    show("beds");
    $('#feed-mode [data-feed="active"]').click();
    $("#feed").scrollIntoView({ block: "nearest" });
    $("#feed").focus({ preventScroll: true });
  });
  $("#burden-step").addEventListener("change", (e) => { state.burdenStep = Number(e.target.value); renderBurden(); });

  for (const [id, tip] of [["#globe", globeTip], ["#burden", burdenTip]]) {
    $(id).addEventListener("pointerover", tip);
    $(id).addEventListener("pointerleave", hideTip);
  }
  $("#globe").addEventListener("focusin", globeTip);
  $("#globe").addEventListener("focusout", hideTip);
  $("#globe").addEventListener("click", (e) => { const g = e.target.closest(".bed"); if (g) openDrawer(g.dataset.pid); });
  $("#globe").addEventListener("keydown", (e) => { const g = e.target.closest(".bed"); if (g && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); openDrawer(g.dataset.pid); } });
  $("#trend").addEventListener("pointermove", trendHover);
  $("#trend").addEventListener("pointerleave", trendHover);

  $("#d-charts").addEventListener("pointermove", chartHover);
  $("#d-charts").addEventListener("pointerleave", chartHover);

  document.addEventListener("click", (e) => {
    const ack = e.target.closest("[data-ack]");
    if (ack) { openAck(ack.dataset.ack); return; }
    if (e.target.closest("[data-close]")) closeDrawer();
    if (e.target.closest("[data-cancel]") || e.target.id === "ack-dialog") closeAck();
    const card = e.target.closest(".feed .alert, .u");
    if (card) openDrawer(card.dataset.pid);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#ack-dialog").classList.contains("hidden")) closeAck(); else closeDrawer();
  });
  $("#ack-form").addEventListener("submit", submitAck);
  setInterval(() => { if (state.drawerPid && $("#tip").classList.contains("hidden")) loadDrawer(); }, 5000);
  let resizing;
  window.addEventListener("resize", () => { clearTimeout(resizing); resizing = setTimeout(() => { if (state.keys.length) renderAll(); loadDrawer(); }, 120); });
}

wire();
show(new URLSearchParams(location.hash.slice(1)).get("view") || "ward");
connect();
