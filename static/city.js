// 2D top-down city renderer on an HTML canvas.
// Static scenery is drawn once per season into an offscreen canvas; each frame only draws cars,
// people, lighting and weather, so 31 agents stay smooth.
'use strict';

const T = 20; // base tile size in px

const SEASON = {
  spring: { grass: '#8fcf6b', grass2: '#7fc25c', tree: ['#5aa845', '#f7a8c8'], park: '#86c964', roof: 0 },
  summer: { grass: '#6fbf4a', grass2: '#62b23f', tree: ['#2e8b3a', '#3d9b45'], park: '#5fb646', roof: 0 },
  autumn: { grass: '#b4b25a', grass2: '#a8a44f', tree: ['#d9822b', '#c0392b', '#e5b33a'], park: '#a9a552', roof: 0 },
  winter: { grass: '#e8eef3', grass2: '#dde6ee', tree: ['#8d7b6a'], park: '#e3eaf0', roof: 1 },
};

class City {
  constructor(canvas, onPick) {
    this.c = canvas;
    this.ctx = canvas.getContext('2d');
    this.onPick = onPick;
    this.map = null;
    this.state = null;
    this.fetchedAt = 0;
    this.bg = null;
    this.bgSeason = null;
    this.hits = [];
    this.particles = [];
    this.selected = null;
    this.reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    canvas.addEventListener('click', e => this.click(e));
    canvas.addEventListener('mousemove', e => this.hover(e));
    new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
  }

  setMap(map) { this.map = map; this.resize(); }
  setState(s) { this.state = s; this.fetchedAt = performance.now(); }

  simNow() {
    if (!this.state) return 0;
    return this.state.sim_minutes + this.state.speed * (performance.now() - this.fetchedAt) / 1000;
  }

  resize() {
    if (!this.map) return;
    const wrap = this.c.parentElement;
    const w = wrap.clientWidth;
    const scale = w / (this.map.w * T);
    this.scale = scale;
    this.dpr = window.devicePixelRatio || 1;
    this.c.style.width = w + 'px';
    this.c.style.height = (this.map.h * T * scale) + 'px';
    this.c.width = Math.round(w * this.dpr);
    this.c.height = Math.round(this.map.h * T * scale * this.dpr);
    this.bgSeason = null;
  }

  // ------------------------------------------------------------ static scenery
  drawBackground(season) {
    const m = this.map, S = SEASON[season];
    const off = document.createElement('canvas');
    const k = this.scale * this.dpr;
    off.width = this.c.width; off.height = this.c.height;
    const g = off.getContext('2d');
    g.setTransform(k, 0, 0, k, 0, 0);
    g.fillStyle = S.grass; g.fillRect(0, 0, m.w * T, m.h * T);
    // grass texture
    for (let y = 0; y < m.h; y++) for (let x = 0; x < m.w; x++) {
      if ((x * 7 + y * 13) % 5 === 0) { g.fillStyle = S.grass2; g.fillRect(x * T + 4, y * T + 6, 3, 3); }
    }
    // park
    const p = m.park;
    g.fillStyle = S.park; g.fillRect(p.x * T, p.y * T, p.w * T, p.h * T);
    g.fillStyle = season === 'winter' ? '#cfe3f2' : '#5aa9e6';
    g.beginPath(); g.ellipse((p.x + 5) * T, (p.y + 3.5) * T, 2.6 * T, 1.6 * T, 0, 0, 7); g.fill();
    g.fillStyle = '#c9b48a';
    g.fillRect(p.x * T, (p.y + 3.3) * T, 2.2 * T, 0.4 * T); g.fillRect((p.x + 7.8) * T, (p.y + 3.3) * T, 2.2 * T, 0.4 * T);
    for (const [dx, dy] of [[1, 1], [8.5, 1], [1, 6], [8.5, 6], [2, 4.8], [8, 2.2]]) this.tree(g, (p.x + dx) * T, (p.y + dy) * T, S, season, dx + dy);
    // roads
    g.fillStyle = '#5b6470';
    for (const r of m.road_rows) g.fillRect(m.road_cols[0] * T, r * T, (m.road_cols.at(-1) - m.road_cols[0] + 1) * T, T);
    for (const c of m.road_cols) g.fillRect(c * T, m.road_rows[0] * T, T, (m.road_rows.at(-1) - m.road_rows[0] + 1) * T);
    g.strokeStyle = season === 'winter' ? '#f3f6f9' : '#e8d36a'; g.lineWidth = 1; g.setLineDash([6, 6]);
    for (const r of m.road_rows) { g.beginPath(); g.moveTo(m.road_cols[0] * T, r * T + T / 2); g.lineTo((m.road_cols.at(-1) + 1) * T, r * T + T / 2); g.stroke(); }
    for (const c of m.road_cols) { g.beginPath(); g.moveTo(c * T + T / 2, m.road_rows[0] * T); g.lineTo(c * T + T / 2, (m.road_rows.at(-1) + 1) * T); g.stroke(); }
    g.setLineDash([]);
    if (season === 'winter') { // snow banks along roads
      g.fillStyle = 'rgba(255,255,255,.55)';
      for (const r of m.road_rows) g.fillRect(m.road_cols[0] * T, r * T, (m.road_cols.at(-1) - m.road_cols[0] + 1) * T, 2);
    }
    // trees on the spare middle row of each block and on empty lots
    for (let bi = 0; bi < 4; bi++) for (let bj = 0; bj < 4; bj++) {
      if (bi === 2 && bj === 1) continue;
      const y = m.road_rows[bi] + 4, x0 = m.road_cols[bj] + 1;
      for (let i = 0; i < 10; i += 2) this.tree(g, (x0 + i + 0.5) * T, (y + 0.5) * T, S, season, bi * 7 + bj * 3 + i);
    }
    for (const e of m.empty_lots) {
      this.tree(g, (e.x + 0.8) * T, (e.y + 0.9) * T, S, season, e.x);
      this.tree(g, (e.x + 2.2) * T, (e.y + 2.1) * T, S, season, e.y);
    }
    // buildings
    for (const pl of Object.values(m.places)) this.building(g, pl, season);
    this.bg = off; this.bgSeason = season + this.c.width;
  }

  tree(g, x, y, S, season, seed) {
    g.fillStyle = '#6d4c33'; g.fillRect(x - 1.5, y, 3, 6);
    if (season === 'winter') {
      g.strokeStyle = '#7a6655'; g.lineWidth = 1.5;
      g.beginPath(); g.moveTo(x, y); g.lineTo(x - 5, y - 6); g.moveTo(x, y); g.lineTo(x + 5, y - 7); g.moveTo(x, y + 1); g.lineTo(x, y - 9); g.stroke();
      g.fillStyle = '#fff'; g.fillRect(x - 5, y - 7, 3, 1.5); g.fillRect(x + 3, y - 8, 3, 1.5);
      return;
    }
    const cols = S.tree;
    g.fillStyle = cols[0]; g.beginPath(); g.arc(x, y - 3, 7, 0, 7); g.fill();
    if (cols.length > 1) { g.fillStyle = cols[1 + (seed % (cols.length - 1))]; g.beginPath(); g.arc(x + 2, y - 5, 4, 0, 7); g.fill(); }
  }

  building(g, pl, season) {
    const x = pl.x * T, y = pl.y * T, w = pl.w * T, h = pl.h * T;
    const snow = season === 'winter';
    // driveway to the road
    const dx = pl.door[0] * T, dy = pl.door[1] * T;
    g.fillStyle = '#b9b2a6';
    if (dy < y) g.fillRect(dx + 6, dy + T, 8, y - dy - T + 4); else g.fillRect(dx + 6, y + h - 4, 8, dy - (y + h) + 4);
    if (pl.kind === 'home') {
      const hue = (parseInt(pl.id.slice(5), 10) * 47) % 360;
      g.fillStyle = `hsl(${hue},35%,82%)`; g.fillRect(x + 8, y + 14, w - 16, h - 22);
      g.fillStyle = snow ? '#f8fbff' : `hsl(${hue},45%,42%)`;
      g.beginPath(); g.moveTo(x + 4, y + 16); g.lineTo(x + w / 2, y + 4); g.lineTo(x + w - 4, y + 16); g.closePath(); g.fill();
      g.fillStyle = '#5b4636'; g.fillRect(x + w / 2 - 3, y + h - 16, 6, 8);
    } else if (pl.kind === 'office') {
      g.fillStyle = '#e9edf2'; g.fillRect(x + 3, y + 3, w - 6, h - 6);
      g.fillStyle = pl.color; g.fillRect(x + 3, y + 3, w - 6, 12);
      if (snow) { g.fillStyle = '#fff'; g.fillRect(x + 3, y + 3, w - 6, 3); }
      g.fillStyle = '#9fb0c2';
      for (let r = 0; r < 3; r++) for (let cc = 0; cc < 4; cc++) g.fillRect(x + 9 + cc * 11, y + 20 + r * 11, 6, 6);
      g.fillStyle = '#fff'; g.font = '600 8px Inter, system-ui, sans-serif'; g.textAlign = 'center';
      g.fillText(pl.sector === 'hq' ? 'HQ' : pl.name.replace(' office', '').split(' ')[0].toUpperCase().slice(0, 9), x + w / 2, y + 12);
    } else {
      g.fillStyle = '#f3e9dc'; g.fillRect(x + 6, y + 10, w - 12, h - 16);
      g.fillStyle = pl.color;
      for (let i = 0; i < 5; i++) { g.fillStyle = i % 2 ? '#fff' : pl.color; g.fillRect(x + 6 + i * (w - 12) / 5, y + 8, (w - 12) / 5, 7); }
      if (snow) { g.fillStyle = '#fff'; g.fillRect(x + 6, y + 6, w - 12, 3); }
      g.fillStyle = '#333'; g.font = '600 7px Inter, system-ui, sans-serif'; g.textAlign = 'center';
      g.fillText(pl.name.split(' ')[0], x + w / 2, y + h - 10);
    }
  }

  // ------------------------------------------------------------ frame
  frame() {
    const s = this.state, m = this.map;
    if (!s || !m) return;
    const cal = s.calendar;
    if (this.bgSeason !== cal.season + this.c.width) this.drawBackground(cal.season);
    const g = this.ctx, k = this.scale * this.dpr;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.drawImage(this.bg, 0, 0);
    g.setTransform(k, 0, 0, k, 0, 0);
    const now = this.simNow();
    const light = this.lightAt(now, cal);
    this.hits = [];

    // people at places
    const at = {};
    for (const a of s.agents) if (a.place && !a.t0) (at[a.place] ||= []).push(a);
    for (const a of s.agents) {
      if (a.t0 && now >= a.t1) (at[a.to] ||= []).push(a); // arrived since last poll
    }
    // lit windows at night
    if (light < 0.6) {
      for (const [pid, list] of Object.entries(at)) {
        const pl = m.places[pid]; if (!pl) continue;
        const awake = list.some(a => a.activity !== 'sleeping');
        if (!awake) continue;
        g.fillStyle = `rgba(255,214,120,${0.9 - light})`;
        if (pl.kind === 'home') g.fillRect(pl.x * T + 15, pl.y * T + 19, 7, 6);
        else if (pl.kind === 'office') for (let r = 0; r < 3; r++) for (let cc = 0; cc < 4; cc++) g.fillRect(pl.x * T + 9 + cc * 11, pl.y * T + 20 + r * 11, 6, 6);
        else g.fillRect(pl.x * T + 10, pl.y * T + 20, pl.w * T - 20, 8);
      }
    }
    for (const [pid, list] of Object.entries(at)) {
      const pl = m.places[pid]; if (!pl) continue;
      list.forEach((a, i) => {
        const cols = pl.kind === 'office' ? 6 : 3;
        const px = pl.x * T + 8 + (i % cols) * (pl.kind === 'office' ? 8.5 : 9) + (pl.kind === 'home' ? 6 : 0);
        const py = pl.y * T + pl.h * T - 4 - Math.floor(i / cols) * 8;
        this.person(g, a, px, py);
      });
    }

    // cars
    for (const a of s.agents) {
      if (!a.t0 || now >= a.t1 || now < a.t0) continue;
      const t = (now - a.t0) / (a.t1 - a.t0);
      const pos = this.along(a.path, t);
      this.car(g, a, pos, light);
    }

    // street lamps
    if (light < 0.5) {
      g.fillStyle = `rgba(255,220,140,${(0.5 - light) * 0.5})`;
      for (const r of m.road_rows) for (const c of m.road_cols) { g.beginPath(); g.arc(c * T + T / 2, r * T + T / 2, 14, 0, 7); g.fill(); }
    }
    // lighting overlay
    const dark = 1 - light;
    if (dark > 0) { g.fillStyle = `rgba(12,22,58,${0.62 * dark})`; g.fillRect(0, 0, m.w * T, m.h * T); }
    const mod = now % 1440;
    if (light > 0 && light < 1) { g.fillStyle = `rgba(255,140,60,${0.18 * (1 - Math.abs(light - 0.5) * 2)})`; g.fillRect(0, 0, m.w * T, m.h * T); }
    else if (light === 1 && mod > 690 && mod < 810) { g.fillStyle = 'rgba(255,250,220,.06)'; g.fillRect(0, 0, m.w * T, m.h * T); }
    // badges drawn above the lighting so they stay visible at night
    for (const h of this.hits) if (h.a.waiting) this.badge(g, h.x, h.y - 9);
    if (this.selected) { const h = this.hits.find(h => h.a.id === this.selected); if (h) { g.strokeStyle = '#ff7a1a'; g.lineWidth = 2; g.beginPath(); g.arc(h.x, h.y, 8, 0, 7); g.stroke(); } }
    this.weather(g, cal);
  }

  lightAt(now, cal) {
    const mod = now % 1440;
    const [rh, rm] = cal.sunrise.split(':').map(Number), [sh, sm] = cal.sunset.split(':').map(Number);
    const rise = rh * 60 + rm, set = sh * 60 + sm;
    if (mod <= rise - 45 || mod >= set + 45) return 0;
    if (mod < rise + 45) return (mod - (rise - 45)) / 90;
    if (mod > set - 45) return ((set + 45) - mod) / 90;
    return 1;
  }

  along(path, t) {
    if (path.length < 2) return { x: (path[0][0] + 0.5) * T, y: (path[0][1] + 0.5) * T, ang: 0 };
    const f = Math.max(0, Math.min(1, t)) * (path.length - 1);
    const i = Math.min(path.length - 2, Math.floor(f)), r = f - i;
    const [x0, y0] = path[i], [x1, y1] = path[i + 1];
    const ang = Math.atan2(y1 - y0, x1 - x0);
    // drive on the right-hand lane
    const ox = -Math.sin(ang) * 4, oy = Math.cos(ang) * 4;
    return { x: (x0 + (x1 - x0) * r + 0.5) * T + ox, y: (y0 + (y1 - y0) * r + 0.5) * T + oy, ang };
  }

  car(g, a, p, light) {
    g.save(); g.translate(p.x, p.y); g.rotate(p.ang);
    g.fillStyle = 'rgba(0,0,0,.25)'; g.fillRect(-6, -3, 13, 7);
    g.fillStyle = a.color; g.fillRect(-7, -4, 14, 8);
    g.fillStyle = 'rgba(255,255,255,.75)'; g.fillRect(1, -3, 3, 6);
    if (light < 0.7) { g.fillStyle = 'rgba(255,240,180,.85)'; g.beginPath(); g.moveTo(7, -3); g.lineTo(20, -7); g.lineTo(20, 7); g.lineTo(7, 3); g.fill(); }
    g.restore();
    this.hits.push({ a, x: p.x, y: p.y });
  }

  person(g, a, x, y) {
    const sleeping = a.activity === 'sleeping';
    g.fillStyle = sleeping ? 'rgba(60,60,80,.55)' : a.color;
    g.beginPath(); g.arc(x, y, 3.4, 0, 7); g.fill();
    g.strokeStyle = '#fff'; g.lineWidth = 1; g.stroke();
    if (a.job) { g.fillStyle = '#ffd54f'; g.fillRect(x - 3, y - 7, 6 * a.job.progress, 1.6); }
    if (sleeping) { g.fillStyle = '#fff'; g.font = '700 6px system-ui'; g.fillText('z', x + 4, y - 3); }
    this.hits.push({ a, x, y });
  }

  badge(g, x, y) {
    g.fillStyle = '#ff7a1a'; g.beginPath(); g.arc(x, y, 5, 0, 7); g.fill();
    g.strokeStyle = '#fff'; g.lineWidth = 1.2; g.stroke();
    g.fillStyle = '#10223a'; g.font = '800 8px system-ui'; g.textAlign = 'center'; g.fillText('!', x, y + 3);
  }

  weather(g, cal) {
    const m = this.map, W = m.w * T, H = m.h * T;
    let kind = cal.weather === 'snow' ? 'snow' : cal.weather === 'rain' ? 'rain' : cal.season === 'autumn' ? 'leaves' : null;
    if (this.reduced || this.state.speed === 0) kind = kind && this.particles.length ? kind : null;
    const want = { snow: 140, rain: 160, leaves: 26 }[kind] || 0;
    while (this.particles.length < want) this.particles.push({ x: Math.random() * W, y: Math.random() * H, v: 0.6 + Math.random(), s: Math.random() });
    if (this.particles.length > want) this.particles.length = want;
    const moving = !this.reduced && this.state.speed > 0;
    for (const p of this.particles) {
      if (moving) {
        if (kind === 'rain') { p.y += 9 * p.v; p.x -= 1.5; }
        else if (kind === 'snow') { p.y += 0.9 * p.v; p.x += Math.sin((p.y + p.s * 100) / 20) * 0.5; }
        else { p.y += 0.8 * p.v; p.x += Math.sin((p.y + p.s * 50) / 15) * 1.2; }
        if (p.y > H) { p.y = -5; p.x = Math.random() * W; }
        if (p.x < 0) p.x = W;
      }
      if (kind === 'rain') { g.strokeStyle = 'rgba(190,210,240,.55)'; g.lineWidth = 1; g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(p.x - 2, p.y + 7); g.stroke(); }
      else if (kind === 'snow') { g.fillStyle = 'rgba(255,255,255,.9)'; g.beginPath(); g.arc(p.x, p.y, 1 + p.s * 1.4, 0, 7); g.fill(); }
      else { g.fillStyle = ['#d9822b', '#c0392b', '#e5b33a'][Math.floor(p.s * 3)]; g.save(); g.translate(p.x, p.y); g.rotate(p.y / 20); g.fillRect(-2, -1, 4, 2.4); g.restore(); }
    }
  }

  // ------------------------------------------------------------ picking
  toBase(e) {
    const r = this.c.getBoundingClientRect();
    return { x: (e.clientX - r.left) / this.scale, y: (e.clientY - r.top) / this.scale };
  }

  pick(e) {
    const p = this.toBase(e);
    let best = null, bd = 10;
    for (const h of this.hits) { const d = Math.hypot(h.x - p.x, h.y - p.y); if (d < bd) { bd = d; best = h.a; } }
    return best;
  }

  click(e) {
    const a = this.pick(e);
    if (a) { this.selected = a.id; this.onPick(a.id); }
  }

  hover(e) {
    const a = this.pick(e);
    this.c.style.cursor = a ? 'pointer' : 'default';
    this.c.title = a ? `${a.name}: ${a.activity}` : '';
  }
}
