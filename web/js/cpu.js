// Processor: a radar of every hardware thread.
//   inner ring  - per-thread load history (oldest at the centre, newest at the edge)
//   outer bars  - current load per thread, with slowly falling peak markers
//   rim         - per-core temperature
// Threads are grouped the way the silicon is: SMT siblings touch, cores and E-core clusters are
// separated by small gaps, and P/E core types by larger ones.

import { Layer, TAU, clamp, damp, heat, css, tempColor, setText, setHTML, sectorPx, fixed, smooth } from './util.js';

const HIST = 120; // samples in the heat ring (60 s at the default 0.5 s interval)
const GAPS = [0, 1.15, 3.4, 8.5].map((d) => (d * Math.PI) / 180); // thread | core | cluster | core type
const TYPE_ORDER = { P: 0, E: 1, C: 2 };

export class CpuModule {
  constructor(root, ui) {
    this.ui = ui;
    const q = (s) => root.querySelector(s);
    this.$ = {
      sub: q('#cpu-sub'), pct: q('#cpu-pct'), split: q('#cpu-split'),
      freq: q('#cpu-freq'), freqS: q('#cpu-freq-s'), temp: q('#cpu-temp'), tempS: q('#cpu-temp-s'),
      power: q('#cpu-power'), powerS: q('#cpu-power-s'), powerK: q('#cpu-power-k'), load: q('#cpu-load'), loadS: q('#cpu-load-s'),
      sideP: q('#cpu-side-p'), sideE: q('#cpu-side-e'), p: q('#cpu-p'), e: q('#cpu-e'), key: q('#cpu-key'),
    };
    this.layer = new Layer(q('#cpu-radar'));
    this.heatCanvas = document.createElement('canvas');
    this.layer.onresize = () => {
      this.geometry();
      this.heatDirty = true;
    };
    this.ready = false;
    this.pct = 0;
    this.pctTarget = 0;
  }

  init(state) {
    const cpu = state.info.cpu;
    this.threads = cpu.threads;
    const n = (this.n = this.threads.length);
    this.vals = new Float32Array(n);
    this.target = new Float32Array(n);
    this.peak = new Float32Array(n);
    this.hold = new Float32Array(n);
    this.temps = new Float32Array(n).fill(NaN);
    this.tempTarget = new Float32Array(n).fill(NaN);
    this.hist = Array.from({ length: n }, () => []);
    for (const s of state.history.slice(-HIST)) this.push(s);

    const coresOf = (type) => [...new Set(this.threads.filter((t) => t.type === type).map((t) => t.core))].sort((a, b) => a - b);
    const pCores = coresOf('P');
    const eCores = coresOf('E');
    this.hybrid = pCores.length > 0 && eCores.length > 0;
    this.coreName = new Map();
    pCores.forEach((c, i) => this.coreName.set(`P${c}`, `P${i}`));
    eCores.forEach((c, i) => this.coreName.set(`E${c}`, `E${i}`));
    coresOf('C').forEach((c, i) => this.coreName.set(`C${c}`, `core ${i}`));

    const shape = this.hybrid ? `${pCores.length}P + ${eCores.length}E cores` : `${cpu.cores} cores`;
    setText(this.$.sub, `${cpu.model} · ${shape} · ${n} threads`);
    this.$.sideP.hidden = this.$.sideE.hidden = !this.hybrid;
    // Without RAPL access (most distros keep it root-only) that corner shows context switches.
    this.hasPower = !!cpu.hasPower;
    this.tempDetail = cpu.tempDetail;
    setText(this.$.powerK, this.hasPower ? 'Power' : 'Switches');
    const secs = Math.round(HIST * (state.info.interval || 0.5));
    setText(this.$.key, `inner ring = last ${secs} s`);

    this.buildSlots();
    this.geometry();
    this.heatDirty = true;
    this.ready = true;
  }

  buildSlots() {
    const order = this.threads
      .map((t, idx) => ({ ...t, idx }))
      .sort((a, b) => TYPE_ORDER[a.type] - TYPE_ORDER[b.type] || a.cluster - b.cluster || a.core - b.core || a.id - b.id);
    const n = order.length;
    const level = (a, b) => (a.type !== b.type ? 3 : a.cluster !== b.cluster ? 2 : a.core !== b.core ? 1 : 0);
    const levels = order.map((t, k) => (n > 1 ? level(order[(k - 1 + n) % n], t) : 0));
    const per = (TAU - levels.reduce((sum, l) => sum + GAPS[l], 0)) / n;
    // start at the bottom and sweep clockwise: P-cores fill the left half, E-cores the right
    let a = Math.PI / 2 + GAPS[levels[0]] / 2;
    this.slots = order.map((t, k) => {
      if (k > 0) a += GAPS[levels[k]];
      const slot = { idx: t.idx, type: t.type, core: t.core, a0: a, a1: a + per };
      a += per;
      return slot;
    });
    this.coreArcs = [];
    for (const s of this.slots) {
      const last = this.coreArcs[this.coreArcs.length - 1];
      if (last && last.core === s.core && last.type === s.type) last.a1 = s.a1;
      else this.coreArcs.push({ core: s.core, type: s.type, idx: s.idx, a0: s.a0, a1: s.a1 });
    }
  }

  geometry() {
    const { w, h, ctx } = this.layer;
    const u = this.ui.u;
    this.cx = w / 2;
    this.cy = h / 2;
    const R = Math.max(30, Math.min(w, h) / 2 - 2 * u);
    this.r = { heat0: R * 0.43, heat1: R * 0.715, bar0: R * 0.745, bar1: R * 0.95, temp: R * 0.985 };
    this.gap = Math.max(1, 1.4 * u);
    this.heatCanvas.width = this.layer.canvas.width;
    this.heatCanvas.height = this.layer.canvas.height;
    const g = ctx.createRadialGradient(this.cx, this.cy, this.r.bar0, this.cx, this.cy, this.r.bar1);
    g.addColorStop(0, 'rgba(30,140,128,0.92)');
    g.addColorStop(0.45, 'rgba(79,227,196,0.97)');
    g.addColorStop(1, 'rgba(236,255,251,1)');
    this.barGrad = g;
  }

  push(s) {
    const th = s.cpu?.threads;
    if (!th) return;
    for (let i = 0; i < this.n; i++) {
      const h = this.hist[i];
      h.push(th[i] ?? 0);
      if (h.length > HIST) h.shift();
    }
  }

  update(s, state) {
    const c = s.cpu;
    if (!this.ready || !c?.threads) return;
    this.push(s);
    this.heatDirty = true;
    const byType = { P: [0, 0], E: [0, 0] };
    for (let i = 0; i < this.n; i++) {
      const v = c.threads[i] ?? 0;
      this.target[i] = clamp(v / 100);
      const t = c.threadTemps?.[i];
      this.tempTarget[i] = t == null ? NaN : t;
      const bucket = byType[this.threads[i].type];
      if (bucket) {
        bucket[0] += v;
        bucket[1]++;
      }
    }
    this.pctTarget = c.usage ?? 0;
    setText(this.$.split, `usr ${fixed(c.user, 0)}  sys ${fixed(c.system, 0)}  io ${fixed(c.iowait, 0)}`);
    if (this.hybrid) {
      setHTML(this.$.p, `${Math.round(byType.P[0] / byType.P[1])}<small>%</small>`);
      setHTML(this.$.e, `${Math.round(byType.E[0] / byType.E[1])}<small>%</small>`);
    }

    const mhz = c.mhz || [];
    const valid = mhz.filter((v) => v != null);
    if (valid.length) {
      const avg = valid.reduce((a, b) => a + b, 0) / valid.length;
      setHTML(this.$.freq, `${(avg / 1000).toFixed(2)}<small>GHz</small>`);
      const maxOf = (type) => Math.max(0, ...this.threads.map((t, i) => (t.type === type ? mhz[i] || 0 : 0)));
      setText(this.$.freqS, this.hybrid
        ? `max P ${(maxOf('P') / 1000).toFixed(1)} · E ${(maxOf('E') / 1000).toFixed(1)}`
        : `max ${(Math.max(...valid) / 1000).toFixed(2)} GHz`);
    } else {
      setText(this.$.freq, '—');
      setText(this.$.freqS, 'not reported');
    }

    if (c.temp != null) {
      setHTML(this.$.temp, `${Math.round(c.temp)}<small>°C</small>`);
      this.$.temp.classList.toggle('hot', c.temp >= 80 && c.temp < 92);
      this.$.temp.classList.toggle('crit', c.temp >= 92);
      let hi = -1;
      let hiIdx = -1;
      (c.threadTemps || []).forEach((t, i) => {
        if (t != null && t > hi) {
          hi = t;
          hiIdx = i;
        }
      });
      if (hiIdx >= 0 && this.tempDetail === 'ccd') {
        setText(this.$.tempS, `hottest CCD · ${Math.round(hi)}°`);
      } else if (hiIdx >= 0) {
        const th = this.threads[hiIdx];
        setText(this.$.tempS, `hottest ${this.coreName.get(`${th.type}${th.core}`) || 'core'} · ${Math.round(hi)}°`);
      } else {
        setText(this.$.tempS, 'package sensor');
      }
    } else {
      setText(this.$.temp, '—');
      setText(this.$.tempS, 'no sensor');
    }

    if (!this.hasPower) {
      const rate = (n) => (n >= 1e6 ? [(n / 1e6).toFixed(1), 'M/s'] : [(n / 1e3).toFixed(n >= 1e5 ? 0 : 1), 'k/s']);
      const [v, unit] = rate(c.ctxt || 0);
      setHTML(this.$.power, `${v}<small>${unit}</small>`);
      let peak = 0;
      for (const h of state.history) peak = Math.max(peak, h.cpu?.ctxt || 0);
      setText(this.$.powerS, `context switches · peak ${rate(peak).join(' ')}`);
    } else if (c.power != null) {
      setHTML(this.$.power, `${Math.round(c.power)}<small>W</small>`);
      let peak = 0;
      for (const h of state.history) peak = Math.max(peak, h.cpu?.power || 0);
      setText(this.$.powerS, `peak ${Math.round(peak)} W · 3 min`);
    } else {
      setText(this.$.power, '—');
      setText(this.$.powerS, '');
    }

    if (c.load) {
      setText(this.$.load, c.load[0].toFixed(2));
      const psi = s.psi?.cpu;
      setText(this.$.loadS, `5m ${c.load[1].toFixed(2)} · 15m ${c.load[2].toFixed(2)}${psi >= 1 ? ` · psi ${psi.toFixed(0)}%` : ''}`);
    }
  }

  frame(dt) {
    if (!this.ready) return;
    for (let i = 0; i < this.n; i++) {
      const v = (this.vals[i] = damp(this.vals[i], this.target[i], 0.2, dt));
      if (v >= this.peak[i]) {
        this.peak[i] = v;
        this.hold[i] = 0;
      } else if ((this.hold[i] += dt) > 1.4) {
        this.peak[i] = Math.max(v, this.peak[i] - dt * 0.22);
      }
      const tt = this.tempTarget[i];
      this.temps[i] = Number.isNaN(this.temps[i]) || Number.isNaN(tt) ? tt : damp(this.temps[i], tt, 0.8, dt);
    }
    this.pct = damp(this.pct, this.pctTarget, 0.25, dt);
    setText(this.$.pct, String(Math.round(this.pct)));
    if (this.heatDirty) {
      this.drawHeat();
      this.heatDirty = false;
    }
    this.draw();
  }

  drawHeat() {
    const L = this.layer;
    const ctx = this.heatCanvas.getContext('2d');
    ctx.setTransform(L.dpr, 0, 0, L.dpr, 0, 0);
    ctx.clearRect(0, 0, L.w, L.h);
    const { cx, cy, r, gap } = this;
    for (const s of this.slots) {
      const hist = smooth(this.hist[s.idx], 1);
      const len = hist.length;
      const g = ctx.createRadialGradient(cx, cy, r.heat0, cx, cy, r.heat1);
      for (let k = 0; k < HIST; k++) {
        const j = len - HIST + k;
        const f = k / (HIST - 1);
        if (j < 0) {
          g.addColorStop(f, 'rgba(0,0,0,0)');
          continue;
        }
        const c = heat(hist[j] / 100);
        const age = Math.min(1, f / 0.22); // the oldest ~13 s dissolve into the core
        g.addColorStop(f, css(c, c[3] * (0.25 + 0.75 * age)));
      }
      ctx.fillStyle = g;
      ctx.beginPath();
      sectorPx(ctx, cx, cy, r.heat0, r.heat1, s.a0, s.a1, gap);
      ctx.fill();
    }
  }

  draw() {
    const { ctx, w, h } = this.layer;
    const { cx, cy, r, gap } = this;
    const u = this.ui.u;
    ctx.clearRect(0, 0, w, h);
    ctx.drawImage(this.heatCanvas, 0, 0, w, h);

    ctx.lineWidth = 1;
    ctx.strokeStyle = 'rgba(160,195,235,0.08)';
    ctx.beginPath();
    ctx.arc(cx, cy, r.heat0 - 7 * u, 0, TAU);
    ctx.stroke();

    ctx.beginPath();
    for (const s of this.slots) sectorPx(ctx, cx, cy, r.bar0, r.bar1, s.a0, s.a1, gap);
    ctx.fillStyle = 'rgba(150,190,235,0.055)';
    ctx.fill();

    const span = r.bar1 - r.bar0;
    ctx.beginPath();
    for (const s of this.slots) {
      const v = this.vals[s.idx];
      if (v > 0.003) sectorPx(ctx, cx, cy, r.bar0, r.bar0 + span * Math.max(v, 0.025), s.a0, s.a1, gap);
    }
    ctx.save();
    ctx.shadowColor = 'rgba(79,227,196,0.6)';
    ctx.shadowBlur = 16 * u;
    ctx.fillStyle = this.barGrad;
    ctx.fill();
    ctx.restore();

    ctx.beginPath();
    for (const s of this.slots) {
      const p = this.peak[s.idx];
      if (p < 0.03) continue;
      const rr = r.bar0 + span * p;
      const d = gap / 2 / rr;
      ctx.moveTo(cx + Math.cos(s.a0 + d) * rr, cy + Math.sin(s.a0 + d) * rr);
      ctx.arc(cx, cy, rr, s.a0 + d, s.a1 - d);
    }
    ctx.strokeStyle = 'rgba(230,255,250,0.8)';
    ctx.lineWidth = 1.4 * u;
    ctx.stroke();

    ctx.lineWidth = 2.6 * u;
    for (const arc of this.coreArcs) {
      const d = gap / 2 / r.temp;
      ctx.strokeStyle = css(tempColor(this.temps[arc.idx]), 0.92);
      ctx.beginPath();
      ctx.arc(cx, cy, r.temp, arc.a0 + d, arc.a1 - d);
      ctx.stroke();
    }
  }
}
