// The ward as a globe. Every bed is an island of hexagons on the visible half of a sphere:
// bright hexagons = NEWS2 points, the colour of the numbered marker = the worst active alert.
// All beds face the viewer and the globe never turns, because a bed that is out of sight is a safety problem.

const CAP = 1.2; // how far the islands may go from the centre of the sphere, in radians
const SVG = "http://www.w3.org/2000/svg";

const project = (u, v) => {
  const rho = Math.hypot(u, v), f = rho ? Math.sin(rho) / rho : 1;
  return [u * f, v * f];
};
const noise = (i, j) => { const s = Math.sin(i * 127.1 + j * 311.7) * 43758.5453; return s - Math.floor(s); };

// Where each bed goes. `blocked` holds the parts of the sphere that are behind a card, in units of its radius.
export function layout(beds, blocked = []) {
  const n = Math.max(1, beds.length);
  const pitch = Math.sqrt((Math.PI * CAP * CAP) / Math.max(1200, n * (blocked.length ? 74 : 62)) / 0.866);
  const cells = [];
  const span = Math.ceil(CAP / pitch) + 1;
  for (let j = -Math.ceil(span * 1.16); j <= span * 1.16; j++) {
    for (let i = -span - 1; i <= span; i++) {
      const u = pitch * (i + (j & 1) / 2), v = pitch * j * 0.866;
      if (Math.hypot(u, v) > CAP) continue;
      const [x, y] = project(u, v);
      if (blocked.some((b) => x > b.x0 && x < b.x1 && y > b.y0 && y < b.y1)) continue;
      const rho = Math.hypot(u, v), flat = Math.cos(rho); // cells near the edge are seen from the side
      cells.push({ i, j, u, v, x, y, w: flat * (rho ? Math.sin(rho) / rho : 1), f: (1 + flat) / 2 });
    }
  }

  // Give every bed the same visible area, so each island has room for its score. This is k-means on the cells as they
  // appear on screen, where a bed that has too little area gets a head start (`pull`) over its neighbours next round.
  const size = 0.866 * pitch * pitch, share = (cells.reduce((sum, c) => sum + c.w, 0) * size) / n;
  const near = (c, centres) => {
    let a = 0, b = -1, p1 = Infinity, p2 = Infinity;
    for (let k = 0; k < centres.length; k++) {
      const o = centres[k], p = (c.x - o.x) ** 2 + (c.y - o.y) ** 2 - o.pull;
      if (p < p1) { p2 = p1; b = a; p1 = p; a = k; } else if (p < p2) { p2 = p; b = k; }
    }
    const edge = n > 1 ? (p2 - p1) / (2 * Math.hypot(centres[a].x - centres[b].x, centres[a].y - centres[b].y) || 1) : Infinity;
    return [a, edge];
  };
  const centres = beds.map((_, k) => {
    const r = 0.9 * Math.sqrt((k + 0.5) / n), a = k * 2.39996;
    return { x: r * Math.cos(a), y: r * Math.sin(a), pull: 0 };
  });
  for (let round = 0; round < 60; round++) {
    const sum = centres.map(() => [0, 0, 0]);
    for (const c of cells) { const s = sum[near(c, centres)[0]]; s[0] += c.x * c.w; s[1] += c.y * c.w; s[2] += c.w; }
    centres.forEach((o, k) => {
      if (sum[k][2]) { o.x = sum[k][0] / sum[k][2]; o.y = sum[k][1] / sum[k][2]; }
      o.pull += (0.25 * (share - sum[k][2] * size)) / Math.PI;
    });
  }
  for (const o of centres) { // sit exactly on a cell
    const c = cells.reduce((a, x) => (Math.hypot(x.x - o.x, x.y - o.y) < Math.hypot(a.x - o.x, a.y - o.y) ? x : a), cells[0]);
    o.x = c.x;
    o.y = c.y;
  }
  const rows = Math.max(1, Math.round(Math.sqrt(n))), row = (o) => Math.floor(((o.y + 1) / 2) * rows);
  centres.sort((a, b) => row(a) - row(b) || a.x - b.x); // bed numbers read left to right, top to bottom

  const reach = Math.sqrt(share / Math.PI), islands = centres.map((o) => ({ ...o, cells: [] }));
  for (const c of cells) {
    const [k, edge] = near(c, centres), o = centres[k], d = Math.hypot(c.x - o.x, c.y - o.y), a = Math.atan2(c.y - o.y, c.x - o.x);
    const coast = reach * (1.25 + 0.18 * Math.sin(3 * a + k * 1.7) + 0.1 * Math.sin(5 * a + k * 2.9));
    if (d > coast || edge < pitch * c.f * (0.42 + 0.36 * noise(c.i, c.j))) continue; // open water between two beds
    islands[k].cells.push({ ...c, d });
  }
  for (const island of islands) island.cells.sort((a, b) => a.d - b.d);
  return { pitch, islands };
}

function hexagons(cells, pitch, R, size) {
  const r = (pitch / Math.sqrt(3)) * size;
  return cells.map((c) => {
    let d = "";
    for (let k = 0; k < 6; k++) {
      const a = (Math.PI / 3) * k + Math.PI / 6, [x, y] = project(c.u + r * Math.cos(a), c.v + r * Math.sin(a));
      d += `${k ? "L" : "M"}${(x * R).toFixed(1)},${(y * R).toFixed(1)}`;
    }
    return d + "Z";
  }).join("");
}

export class Globe {
  constructor(svg) {
    this.svg = svg;
    this.beds = new Map();
    this.key = "";
  }

  // beds: [{ pid, no }], cards: the elements that float over the sphere
  arrange(beds, cards = []) {
    const box = this.svg.getBoundingClientRect();
    if (!box.width || !beds.length) return false;
    const R = box.width / 2, cx = box.left + R, cy = box.top + R, m = 14;
    const blocked = cards.map((el) => el.getBoundingClientRect())
      .filter((b) => b.width && b.right > box.left && b.left < box.right && b.bottom > box.top && b.top < box.bottom)
      .map((b) => ({ x0: (b.left - cx - m) / R, x1: (b.right - cx + m) / R, y0: (b.top - cy - m) / R, y1: (b.bottom - cy + m) / R }));
    const key = JSON.stringify([Math.round(R), beds, blocked.map((b) => Object.values(b).map((v) => Math.round(v * 25)))]);
    if (key === this.key) return false;
    this.key = key;

    const { pitch, islands } = layout(beds, blocked);
    const badge = Math.max(10, Math.min(14, R * 0.047));
    this.svg.setAttribute("viewBox", `${-R} ${-R} ${2 * R} ${2 * R}`);
    const group = this.svg.querySelector("#islands");
    group.replaceChildren();
    this.beds.clear();
    beds.forEach((bed, i) => {
      const island = islands[i], x = island.x * R, y = island.y * R;
      const free = island.cells.filter((c) => Math.hypot(c.x * R - x, c.y * R - y) > badge + pitch * R * 0.3);
      const g = document.createElementNS(SVG, "g");
      g.setAttribute("tabindex", "0");
      g.setAttribute("role", "button");
      g.dataset.pid = bed.pid;
      g.innerHTML = `<path class="hit" d="${hexagons(island.cells, pitch, R, 1.5)}"/><path class="dim"/><path class="lit"/>
        <circle class="pulse" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${badge.toFixed(1)}"/><circle class="mark" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${badge.toFixed(1)}"/>
        <text x="${x.toFixed(1)}" y="${(y + badge * 0.33).toFixed(1)}" font-size="${(badge * 0.94).toFixed(1)}" text-anchor="middle"></text>`;
      g.querySelector("text").textContent = bed.no;
      group.append(g);
      this.beds.set(bed.pid, { g, free, pitch, R, score: -1 });
    });
    return true;
  }

  // one bright hexagon per NEWS2 point, starting next to the marker
  update(pid, { score, severity, acknowledged, label }) {
    const b = this.beds.get(pid);
    if (!b) return;
    const n = Math.min(score || 0, b.free.length);
    if (n !== b.score) {
      b.score = n;
      b.g.querySelector(".lit").setAttribute("d", hexagons(b.free.slice(0, n), b.pitch, b.R, 0.9));
      b.g.querySelector(".dim").setAttribute("d", hexagons(b.free.slice(n), b.pitch, b.R, 0.9));
    }
    const cls = `bed${severity ? ` ${severity}` : ""}${severity && !acknowledged ? " fresh" : ""}`;
    if (b.g.getAttribute("class") !== cls) b.g.setAttribute("class", cls);
    if (b.g.getAttribute("aria-label") !== label) b.g.setAttribute("aria-label", label);
  }
}
