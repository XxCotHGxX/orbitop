// Graphics: activity rings (load, VRAM, power), a 3-minute trace, and memory split by process.
// Works with whatever the driver reports - NVIDIA through NVML; AMD (amdgpu, radeon), Intel
// (i915, xe) and others through sysfs - and leaves out readings a card doesn't have.

import { Layer, TAU, MONO, clamp, damp, css, hex, setText, setHTML, gib, memStr, windowPoints, traceArea, traceLine, smooth, SLATE, esc } from './util.js';

const RINGS = ['#a98cff', '#e29cff', '#7aa2ff'].map(hex);
const COLS = 32;
const ROWS = 2;
const CELLS = COLS * ROWS;
const FREE = [255, 255, 255, 0.045];
const OTHER = [150, 158, 178, 0.5];
const SPARK_SECONDS = 180;

const ghz = (mhz) => (mhz === 0 ? 'idle' : `${(mhz / 1000).toFixed(2)} GHz`);
const fanText = (g) => {
  if (g.fan != null) return g.fan === 0 ? 'idle' : `${g.fan}%`;
  return g.fanRpm === 0 ? 'idle' : `${g.fanRpm} rpm`;
};
// Secondary readings in order of preference; the first six that the card reports are shown.
const STATS = [
  { key: 'temp', label: 'Temp', has: (g) => g.temp != null, text: (g) => `${g.temp}°C`, warn: [80, 88] },
  { key: 'hotspot', label: 'Hotspot', has: (g) => g.hotspot != null, text: (g) => `${g.hotspot}°C`, warn: [95, 105] },
  { key: 'clock', label: 'Core', has: (g) => g.clock != null, text: (g) => ghz(g.clock) },
  { key: 'memClock', label: 'Memory', has: (g) => g.memClock != null, text: (g) => ghz(g.memClock) },
  { key: 'fan', label: 'Fan', has: (g) => g.fan != null || g.fanRpm != null, text: fanText },
  { key: 'pstate', label: 'State', has: (g) => g.pstate != null, text: (g) => `P${g.pstate}` },
  { key: 'codec', label: 'Enc / Dec', has: (g) => g.enc != null || g.dec != null, text: (g) => `${g.enc ?? 0}% / ${g.dec ?? 0}%` },
  { key: 'video', label: 'Video', has: (g) => g.video != null, text: (g) => `${g.video}%` },
  { key: 'memTemp', label: 'VRAM temp', has: (g) => g.memTemp != null, text: (g) => `${g.memTemp}°C`, warn: [90, 100] },
  { key: 'memUtil', label: 'Mem bus', has: (g) => g.memUtil != null, text: (g) => `${g.memUtil}%` },
];

export class GpuModule {
  constructor(root, ui) {
    this.ui = ui;
    this.root = root;
    const q = (s) => root.querySelector(s);
    this.$ = {
      sub: q('#gpu-sub'), right: q('#gpu-right'), util: q('#gpu-util'), utilK: q('#gpu-util-k'),
      lUtil: q('#gpu-l-util'), lVram: q('#gpu-l-vram'), lPower: q('#gpu-l-power'), stats: q('#gpu-stats'),
      vram: q('#vram'), vramTitle: q('#vram-title'), vramTotal: q('#vram-total'), cellsBox: q('.vram-cells'),
      legend: q('#vram-legend'),
    };
    this.rings = new Layer(q('#gpu-rings'));
    this.rings.onresize = () => (this.ringsDirty = true);
    this.spark = new Layer(q('#gpu-spark'));
    this.cells = new Layer(q('#vram-waffle'));
    this.cells.onresize = () => (this.cellsDirty = true);
    this.v = [0, 0, 0];
    this.t = [0, 0, 0];
    this.pct = 0;
    this.pctTarget = 0;
    this.cur = Array.from({ length: CELLS }, () => [...FREE]);
    this.tgt = this.cur.map((c) => [...c]);
    this.seen = new Set();
    this.shown = [];
    this.statEls = new Map();
    this.ready = false;
  }

  init(state) {
    this.index = this.ui.gpuIndex;
    const g = (this.info = state.info.gpus?.[this.index]);
    this.root.classList.toggle('nodata', !g);
    this.ready = !!g;
    this.seen = new Set();
    this.shown = [];
    this.$.stats.replaceChildren();
    if (!g) {
      setText(this.$.sub, '');
      setText(this.$.right, '');
      return;
    }
    const size = g.vramTotal ? ` · ${Math.round(g.vramTotal / 2 ** 30)} GB` : g.integrated ? ' · integrated' : '';
    setText(this.$.sub, `${g.name}${size}`);
    for (const s of state.history) this.observe(s.gpu?.[this.index]);
    this.layoutStats();
    this.ringsDirty = true;
    this.cellsDirty = true;
  }

  /** Remember which readings this card has ever reported, so the layout settles quickly. */
  observe(g) {
    if (!g || g.asleep) return false;
    const before = this.seen.size;
    if (g.util != null) this.seen.add('util');
    if (g.vramUsed != null && g.vramTotal) this.seen.add('vram');
    if (g.power != null && g.powerLimit) this.seen.add('powerRing');
    for (const st of STATS) if (st.has(g)) this.seen.add(st.key);
    return this.seen.size !== before;
  }

  layoutStats() {
    const stats = STATS.filter((st) => this.seen.has(st.key)).slice(0, 6);
    if (stats.map((s) => s.key).join() === this.shown.map((s) => s.key).join()) return;
    this.shown = stats;
    this.statEls = new Map();
    this.$.stats.replaceChildren();
    for (const st of stats) {
      const el = document.createElement('div');
      el.className = 'gs';
      el.innerHTML = `<div class="k">${esc(st.label)}</div><div class="gv">—</div>`;
      this.$.stats.append(el);
      this.statEls.set(st.key, el.lastElementChild);
    }
    this.$.stats.hidden = stats.length === 0;
  }

  update(s, state) {
    const g = this.ready && s.gpu?.[this.index];
    if (!g) return;
    if (this.observe(g)) this.layoutStats();
    const asleep = (this.asleep = !!g.asleep);
    this.root.classList.toggle('asleep', asleep);
    this.t[0] = asleep ? 0 : clamp((g.util ?? 0) / 100);
    this.t[1] = g.vramTotal && g.vramUsed != null ? clamp(g.vramUsed / g.vramTotal) : 0;
    this.t[2] = g.powerLimit && g.power != null ? clamp(g.power / g.powerLimit) : 0;
    this.pctTarget = g.util ?? 0;
    setText(this.$.utilK, asleep ? 'asleep' : this.seen.has('util') ? 'load' : 'no load data');

    const na = (text) => `<small class="na">${text}</small>`;
    setHTML(this.$.lUtil, asleep ? na('asleep') : g.util != null ? `${g.util}<small>%</small>` : na('not reported'));
    if (g.vramTotal && g.vramUsed != null) setHTML(this.$.lVram, `${gib(g.vramUsed)}<small>/ ${gib(g.vramTotal, 0)} GiB</small>`);
    else if (g.vramTotal) setHTML(this.$.lVram, `—<small>/ ${gib(g.vramTotal, 0)} GiB</small>`);
    else setHTML(this.$.lVram, na(this.info.integrated ? 'shared with RAM' : 'not reported'));
    if (g.power != null) setHTML(this.$.lPower, `${Math.round(g.power)}<small>${g.powerLimit ? `/ ${Math.round(g.powerLimit)} ` : ''}W</small>`);
    else setHTML(this.$.lPower, na(asleep ? '—' : 'not reported'));

    for (const st of this.shown) {
      const el = this.statEls.get(st.key);
      const ok = !asleep && st.has(g);
      setText(el, ok ? st.text(g) : '—');
      const v = g[st.key];
      el.classList.toggle('hot', !!(ok && st.warn && v >= st.warn[0] && v < st.warn[1]));
      el.classList.toggle('crit', !!(ok && st.warn && v >= st.warn[1]));
    }
    const busInGrid = this.shown.some((st) => st.key === 'memUtil');
    setText(this.$.right, g.memUtil != null && !busInGrid ? `bus ${g.memUtil}%` : this.info.driver);

    this.assign(g, state.slow.gpuProcs?.[String(this.index)] || []);
  }

  assign(g, procs) {
    const hasVram = !!(g.vramTotal && g.vramUsed != null);
    this.$.vram.hidden = !hasVram && procs.length === 0;
    this.$.cellsBox.hidden = !hasVram;
    setText(this.$.vramTitle, hasVram ? 'VRAM by process' : 'GPU memory by process');
    const legend = [];
    let attributed = 0;
    if (hasVram) {
      const per = g.vramTotal / CELLS;
      const used = Math.min(CELLS, Math.round(g.vramUsed / per));
      const tgt = [];
      for (const p of procs) {
        if (legend.length >= 4) break;
        let k = Math.round(p.vram / per);
        if (k === 0 && p.vram >= per * 0.3) k = 1;
        k = Math.min(k, used - tgt.length);
        const col = this.ui.colors.get(p.name) || SLATE;
        for (let i = 0; i < k; i++) tgt.push([...col, 0.92]);
        legend.push({ name: p.count > 1 ? `${p.name} ×${p.count}` : p.name, value: p.vram, col });
        attributed += p.vram;
      }
      while (tgt.length < used) tgt.push(OTHER);
      while (tgt.length < CELLS) tgt.push(FREE);
      this.tgt = tgt;
      legend.push({ name: 'driver & other', value: Math.max(0, g.vramUsed - attributed), col: OTHER });
      setText(this.$.vramTotal, `${memStr(g.vramUsed)} of ${gib(g.vramTotal, 0)} GiB`);
    } else {
      for (const p of procs.slice(0, 4)) {
        legend.push({ name: p.count > 1 ? `${p.name} ×${p.count}` : p.name, value: p.vram, col: this.ui.colors.get(p.name) || SLATE });
        attributed += p.vram;
      }
      setText(this.$.vramTotal, procs.length ? `${memStr(attributed)} in top apps` : '');
    }
    setHTML(this.$.legend, legend
      .map((l) => `<div class="li"><i style="background:${css(l.col, l.col[3] ?? 0.92)}"></i><span class="ln">${esc(l.name)}</span><span class="lv">${memStr(l.value)}</span></div>`)
      .join(''));
  }

  frame(dt) {
    if (!this.ready) return;
    let moving = false;
    for (let i = 0; i < 3; i++) {
      this.v[i] = damp(this.v[i], this.t[i], 0.3, dt);
      if (Math.abs(this.v[i] - this.t[i]) > 0.0005) moving = true;
    }
    this.pct = damp(this.pct, this.pctTarget, 0.3, dt);
    const none = this.asleep || !this.seen.has('util');
    setText(this.$.util, none ? '—' : String(Math.round(this.pct)));
    this.$.util.parentElement.classList.toggle('none', none);
    if (moving || this.ringsDirty !== false) {
      this.drawRings();
      this.ringsDirty = moving;
    }
    this.sparkAcc = (this.sparkAcc || 0) + dt;
    if (this.sparkAcc >= 1 / 12) {
      this.sparkAcc = 0;
      this.drawSpark();
    }
    if (!this.$.cellsBox.hidden) this.drawCells(dt);
  }

  drawRings() {
    const L = this.rings;
    const { ctx, w, h } = L;
    const u = this.ui.u;
    ctx.clearRect(0, 0, w, h);
    const cx = w / 2;
    const cy = h / 2;
    const th = 12 * u;
    const gap = 7 * u;
    const R0 = Math.min(w, h) / 2 - th / 2 - 8 * u;
    ctx.lineCap = 'round';
    RINGS.forEach((col, i) => {
      const r = R0 - i * (th + gap);
      const v = clamp(this.v[i]);
      ctx.lineWidth = th;
      ctx.strokeStyle = css(col, 0.09);
      ctx.beginPath();
      ctx.arc(cx, cy, r, 0, TAU);
      ctx.stroke();
      if (v < 0.002) return;
      const cap = th / 2 / r;
      const a0 = -Math.PI / 2;
      const a1 = a0 + TAU * v;
      const grad = ctx.createConicGradient(a0 - cap, cx, cy);
      grad.addColorStop(0, css(col, 0.35));
      grad.addColorStop(clamp((TAU * v + 2 * cap) / TAU, 0.001, 1), css(col, 1));
      ctx.save();
      ctx.strokeStyle = grad;
      ctx.shadowColor = css(col, 0.55);
      ctx.shadowBlur = 14 * u;
      ctx.beginPath();
      ctx.arc(cx, cy, r, a0, a1);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = 'rgba(255,255,255,0.9)';
      ctx.beginPath();
      ctx.arc(cx + Math.cos(a1) * r, cy + Math.sin(a1) * r, th * 0.17, 0, TAU);
      ctx.fill();
    });
  }

  drawSpark() {
    const { ctx, w, h } = this.spark;
    const u = this.ui.u;
    ctx.clearRect(0, 0, w, h);
    // Load where the card reports it; otherwise its temperature, so the trace still means something.
    const series = this.seen.has('util') || !this.seen.has('temp') ? 'util' : 'temp';
    const power = this.seen.has('powerRing');
    const { xs, vals } = windowPoints(this.ui, w, SPARK_SECONDS, (s) => s.gpu?.[this.index]);
    if (xs.length >= 2) this.drawSparkLines(ctx, w, h, u, xs, vals, series, power);
    ctx.font = `600 ${9 * u}px ${MONO}`;
    ctx.letterSpacing = `${1.6 * u}px`;
    ctx.textBaseline = 'top';
    let x = 0;
    const label = (text, color) => {
      ctx.fillStyle = color;
      ctx.fillText(text, x, 0);
      x += ctx.measureText(text).width + 6 * u;
    };
    label(series === 'util' ? 'LOAD' : 'TEMP', css(RINGS[0], 0.85));
    if (power) label('· POWER', css(RINGS[2], 0.85));
    label('· 3 MIN', 'rgba(107,117,137,0.85)');
    ctx.letterSpacing = '0px';
  }

  drawSparkLines(ctx, w, h, u, xs, vals, series, power) {
    const top = 16 * u;
    const base = h - 1.5 * u;
    const y = (f) => base - (base - top) * clamp(f);
    const value = series === 'util' ? (g) => (g?.util ?? 0) / 100 : (g) => ((g?.temp ?? 20) - 20) / 80;
    const yu = smooth(vals.map(value), 1).map(y);
    const grad = ctx.createLinearGradient(0, top, 0, base);
    grad.addColorStop(0, css(RINGS[0], 0.42));
    grad.addColorStop(1, css(RINGS[0], 0.02));
    ctx.beginPath();
    traceArea(ctx, xs, yu, base);
    ctx.fillStyle = grad;
    ctx.fill();
    ctx.beginPath();
    traceLine(ctx, xs, yu);
    ctx.strokeStyle = css(RINGS[0], 0.95);
    ctx.lineWidth = 1.4 * u;
    ctx.stroke();
    if (power) {
      const yp = smooth(vals.map((g) => (g?.power ?? 0) / (g?.powerLimit || 1)), 1).map(y);
      ctx.beginPath();
      traceLine(ctx, xs, yp);
      ctx.setLineDash([3 * u, 3 * u]);
      ctx.strokeStyle = css(RINGS[2], 0.9);
      ctx.lineWidth = 1.2 * u;
      ctx.stroke();
      ctx.setLineDash([]);
    }
    ctx.fillStyle = 'rgba(200,215,240,0.1)';
    ctx.fillRect(0, base, w, 1);
    ctx.save();
    ctx.globalCompositeOperation = 'destination-out';
    const fade = ctx.createLinearGradient(0, 0, w * 0.15, 0);
    fade.addColorStop(0, 'rgba(0,0,0,1)');
    fade.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = fade;
    ctx.fillRect(0, 0, w * 0.15, h);
    ctx.restore();
  }

  drawCells(dt) {
    const k = 1 - Math.exp(-dt / 0.35);
    let moving = this.cellsDirty;
    for (let i = 0; i < CELLS; i++) {
      const c = this.cur[i];
      const t = this.tgt[i];
      for (let j = 0; j < 4; j++) {
        const d = t[j] - c[j];
        if (Math.abs(d) > (j === 3 ? 0.002 : 0.4)) {
          c[j] += d * k;
          moving = true;
        } else c[j] = t[j];
      }
    }
    if (!moving) return;
    this.cellsDirty = false;
    const { ctx, w, h } = this.cells;
    const u = this.ui.u;
    const gap = 3 * u;
    const cw = (w - gap * (COLS - 1)) / COLS;
    const ch = (h - gap * (ROWS - 1)) / ROWS;
    ctx.clearRect(0, 0, w, h);
    for (let i = 0; i < CELLS; i++) {
      const col = Math.floor(i / ROWS);
      const row = i % ROWS;
      ctx.fillStyle = css(this.cur[i]);
      ctx.beginPath();
      ctx.roundRect(col * (cw + gap), row * (ch + gap), cw, ch, 2 * u);
      ctx.fill();
    }
  }
}
