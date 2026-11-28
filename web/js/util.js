// Shared helpers: math, colour, formatting, canvas layers and the scrolling waveform.

export const TAU = Math.PI * 2;
export const MONO = '"Orbitop Mono", "JetBrains Mono", "DejaVu Sans Mono", monospace';

export const clamp = (v, lo = 0, hi = 1) => (v < lo ? lo : v > hi ? hi : v);
export const lerp = (a, b, t) => a + (b - a) * t;
/** Frame-rate independent exponential approach of `cur` towards `target` (tau in seconds). */
export const damp = (cur, target, tau, dt) => target + (cur - target) * Math.exp(-dt / Math.max(1e-4, tau));

// ---------------------------------------------------------------------------- colour

export function hex(h) {
  const n = parseInt(h.replace('#', ''), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
export const css = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a ?? c[3] ?? 1})`;

export function ramp(stops) {
  const last = stops[stops.length - 1][1];
  return (t) => {
    if (!(t > stops[0][0])) return stops[0][1];
    for (let i = 1; i < stops.length; i++) {
      const [t1, c1] = stops[i];
      if (t <= t1) {
        const [t0, c0] = stops[i - 1];
        const k = (t - t0) / (t1 - t0);
        return [lerp(c0[0], c1[0], k), lerp(c0[1], c1[1], k), lerp(c0[2], c1[2], k), lerp(c0[3] ?? 1, c1[3] ?? 1, k)];
      }
    }
    return last;
  };
}

export const COLOR = {
  cpu: hex('#4fe3c4'),
  gpu: hex('#a98cff'),
  mem: hex('#ffc66d'),
  net: hex('#5fb4ff'),
  disk: hex('#9be27a'),
  proc: hex('#ff9ac1'),
  white: [236, 241, 250],
};

/** Thread load (0..1) -> colour for the CPU heat ring. */
export const heat = ramp([
  [0.0, [26, 74, 86, 0.1]],
  [0.05, [24, 92, 102, 0.3]],
  [0.18, [22, 136, 134, 0.58]],
  [0.42, [52, 205, 182, 0.86]],
  [0.7, [146, 246, 222, 0.96]],
  [1.0, [255, 255, 255, 1]],
]);

const tempRamp = ramp([
  [25, hex('#5aa9ff')],
  [45, hex('#4fe3c4')],
  [62, hex('#a6e36a')],
  [74, hex('#ffd166')],
  [85, hex('#ff9a4d')],
  [95, hex('#ff4d5e')],
]);
export const tempColor = (c) => (c == null || Number.isNaN(c) ? [107, 117, 137, 1] : tempRamp(c));

/** Categorical colours for applications (shared by memory, VRAM and the process list). */
export const PALETTE = ['#7cc4ff', '#ff9ac1', '#ffd479', '#79e2c0', '#c3a6ff', '#ffab7a', '#b5e86f', '#ff8a80'].map(hex);
export const SLATE = [138, 147, 168];

/** Sticky name -> colour assignment so an app keeps its colour while it stays relevant. */
export class GroupColors {
  constructor(palette) {
    this.palette = palette;
    this.map = new Map();
    this.seen = new Map();
  }
  assign(names) {
    const now = performance.now() / 1000;
    for (const n of names) this.seen.set(n, now);
    for (const [n] of this.map) if (now - (this.seen.get(n) ?? 0) > 90) this.map.delete(n);
    const used = new Set(this.map.values());
    for (const n of names) {
      if (this.map.has(n)) continue;
      const free = this.palette.findIndex((_, i) => !used.has(i));
      if (free < 0) break;
      this.map.set(n, free);
      used.add(free);
    }
  }
  get(name) {
    const i = this.map.get(name);
    return i == null ? null : this.palette[i];
  }
}

// ---------------------------------------------------------------------------- formatting

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
/** Decimal bytes -> [value, unit]. */
export function bytes(n, digits) {
  if (n == null || !Number.isFinite(n)) return ['—', ''];
  let i = 0;
  while (Math.abs(n) >= 999.5 && i < UNITS.length - 1) {
    n /= 1000;
    i++;
  }
  const d = digits ?? (i === 0 || Math.abs(n) >= 100 ? 0 : Math.abs(n) >= 10 ? 1 : 2);
  return [n.toFixed(d), UNITS[i]];
}
export const bytesStr = (n, d) => bytes(n, d).join(' ');
export const rate = (n) => {
  const [v, u] = bytes(n);
  return [v, u ? `${u}/s` : ''];
};
export const rateStr = (n) => rate(n).join(' ');
export const gib = (n, d = 1) => (n == null ? '—' : (n / 2 ** 30).toFixed(d));
/** Binary size for RAM/VRAM, e.g. "1.3 GiB", "820 MiB". */
export function memStr(n) {
  if (n == null) return '—';
  if (n >= 2 ** 30 * 0.995) return `${(n / 2 ** 30).toFixed(n >= 2 ** 30 * 99.5 ? 0 : 1)} GiB`;
  if (n >= 2 ** 20) return `${Math.round(n / 2 ** 20)} MiB`;
  return `${Math.round(n / 1024)} KiB`;
}
export const deg = (v) => (v == null ? '—' : `${Math.round(v)}°`);
export const fixed = (v, d = 1) => (v == null || Number.isNaN(v) ? '—' : v.toFixed(d));

// ---------------------------------------------------------------------------- DOM

export function setText(el, text) {
  if (el && el._t !== text) {
    el._t = text;
    el.textContent = text;
  }
}
export function setHTML(el, html) {
  if (el && el._h !== html) {
    el._h = html;
    el.innerHTML = html;
  }
}
export const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

// ---------------------------------------------------------------------------- canvas

/** A HiDPI canvas that tracks its CSS box. Draw in CSS pixels. */
export class Layer {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.w = 1;
    this.h = 1;
    this.dpr = 1;
    this.onresize = null;
    new ResizeObserver(() => this.resize()).observe(canvas);
    this.resize();
  }
  resize() {
    const r = this.canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const pw = Math.max(1, Math.round(r.width * dpr));
    const ph = Math.max(1, Math.round(r.height * dpr));
    if (pw === this.canvas.width && ph === this.canvas.height && dpr === this.dpr && r.width === this.w) return;
    this.canvas.width = pw;
    this.canvas.height = ph;
    this.w = Math.max(1, r.width);
    this.h = Math.max(1, r.height);
    this.dpr = dpr;
    this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    this.onresize?.();
  }
}

/** Annular sector with a constant pixel gap on both sides (parallel-sided gaps between sectors). */
export function sectorPx(ctx, cx, cy, r0, r1, a0, a1, gap) {
  const h = gap / 2;
  const o0 = a0 + h / r1;
  const o1 = a1 - h / r1;
  const i0 = a0 + h / Math.max(1, r0);
  const i1 = a1 - h / Math.max(1, r0);
  if (o1 <= o0 || i1 <= i0) return;
  ctx.moveTo(cx + Math.cos(o0) * r1, cy + Math.sin(o0) * r1);
  ctx.arc(cx, cy, r1, o0, o1);
  ctx.lineTo(cx + Math.cos(i1) * r0, cy + Math.sin(i1) * r0);
  ctx.arc(cx, cy, r0, i1, i0, true);
  ctx.closePath();
}

/** Smooth polyline through points (quadratic midpoint smoothing). */
export function traceLine(ctx, xs, ys) {
  const n = xs.length;
  if (n === 0) return;
  ctx.moveTo(xs[0], ys[0]);
  if (n === 1) return;
  for (let i = 1; i < n - 1; i++) ctx.quadraticCurveTo(xs[i], ys[i], (xs[i] + xs[i + 1]) / 2, (ys[i] + ys[i + 1]) / 2);
  ctx.lineTo(xs[n - 1], ys[n - 1]);
}
/** Same curve, closed down to `base` so it can be filled. */
export function traceArea(ctx, xs, ys, base) {
  const n = xs.length;
  if (n < 2) return;
  ctx.moveTo(xs[0], base);
  ctx.lineTo(xs[0], ys[0]);
  for (let i = 1; i < n - 1; i++) ctx.quadraticCurveTo(xs[i], ys[i], (xs[i] + xs[i + 1]) / 2, (ys[i] + ys[i + 1]) / 2);
  ctx.lineTo(xs[n - 1], ys[n - 1]);
  ctx.lineTo(xs[n - 1], base);
  ctx.closePath();
}

/** Points of `history` that are visible in a `seconds`-wide scrolling window, as x/value arrays. */
export function windowPoints(ui, w, seconds, get) {
  const hist = ui.state.history;
  const tEnd = ui.now - ui.interval; // one-sample delay so new points slide in from the right edge
  const pps = w / seconds;
  const xs = [];
  const vals = [];
  for (let i = hist.length - 1; i >= 0; i--) {
    const s = hist[i];
    const x = w - (tEnd - s.t) * pps;
    const v = get(s);
    xs.push(x);
    vals.push(v);
    if (x < 0) break;
  }
  xs.reverse();
  vals.reverse();
  return { xs, vals };
}

/** Triangular-kernel smoothing; keeps bursty 0.5 s samples from rendering as needles. */
export function smooth(vals, radius) {
  if (radius <= 0) return vals;
  const n = vals.length;
  const out = new Array(n);
  for (let i = 0; i < n; i++) {
    let sum = 0;
    let wsum = 0;
    for (let k = -radius; k <= radius; k++) {
      const j = i + k;
      if (j < 0 || j >= n) continue;
      const wk = radius + 1 - Math.abs(k);
      sum += vals[j] * wk;
      wsum += wk;
    }
    out[i] = sum / wsum;
  }
  return out;
}

/** Value of a polyline at x (linear), for the live dot at the right edge. */
function valueAt(xs, ys, x) {
  for (let i = xs.length - 1; i > 0; i--) {
    if (xs[i - 1] <= x) {
      const t = clamp((x - xs[i - 1]) / (xs[i] - xs[i - 1] || 1));
      return lerp(ys[i - 1], ys[i], t);
    }
  }
  return ys[0];
}

/**
 * Mirrored, auto-scaling, smoothly scrolling waveform: one series above the axis (coloured),
 * one below (white). Used for network down/up and disk read/write. Amplitude is square-root
 * scaled so background chatter stays visible next to big transfers.
 */
export class MirrorWave {
  constructor(canvas, ui, { top, bottom, floor, seconds, get, labels = true, smoothing = 2 }) {
    this.layer = new Layer(canvas);
    this.ui = ui;
    this.top = top;
    this.bottom = bottom;
    this.floor = floor;
    this.seconds = seconds;
    this.get = get;
    this.labels = labels;
    this.smoothing = smoothing;
    this.scale = [floor, floor];
  }

  draw(dt) {
    const { ctx, w, h } = this.layer;
    const u = this.ui.u;
    ctx.clearRect(0, 0, w, h);
    const { xs, vals } = windowPoints(this.ui, w, this.seconds, this.get);
    if (xs.length < 2) return;
    const a = smooth(vals.map((v) => v[0] || 0), this.smoothing);
    const b = smooth(vals.map((v) => v[1] || 0), this.smoothing);
    let maxA = 0;
    let maxB = 0;
    for (let i = 0; i < xs.length; i++) {
      if (xs[i] > w + 1) continue;
      maxA = Math.max(maxA, a[i]);
      maxB = Math.max(maxB, b[i]);
    }
    for (const [k, m] of [[0, maxA], [1, maxB]]) {
      const target = Math.max(this.floor, m * 1.15);
      this.scale[k] = damp(this.scale[k], target, target > this.scale[k] ? 0.25 : 4, dt);
    }
    const mid = Math.round(h / 2);
    const amp = h / 2 - 3 * u;
    const ya = a.map((v) => mid - 1 - amp * Math.sqrt(clamp(v / this.scale[0])));
    const yb = b.map((v) => mid + 1 + amp * Math.sqrt(clamp(v / this.scale[1])));

    this.series(ctx, xs, ya, mid, mid - amp, this.top, 0.5, u);
    this.series(ctx, xs, yb, mid, mid + amp, this.bottom, 0.22, u);

    ctx.fillStyle = 'rgba(200,215,240,0.10)';
    ctx.fillRect(0, mid - 0.5, w, 1);

    // fade the oldest data into the background
    ctx.save();
    ctx.globalCompositeOperation = 'destination-out';
    const fw = w * 0.14;
    const fade = ctx.createLinearGradient(0, 0, fw, 0);
    fade.addColorStop(0, 'rgba(0,0,0,1)');
    fade.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = fade;
    ctx.fillRect(0, 0, fw, h);
    ctx.restore();

    // live dots at the leading edge
    const xr = w - 3 * u;
    this.dot(ctx, xr, valueAt(xs, ya, xr), this.top, u);
    this.dot(ctx, xr, valueAt(xs, yb, xr), this.bottom, u);

    if (this.labels) {
      ctx.font = `${10.5 * u}px ${MONO}`;
      ctx.fillStyle = 'rgba(150,163,186,0.75)';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(rateStr(this.scale[0]), 0, 1 * u);
      ctx.textBaseline = 'bottom';
      ctx.fillText(rateStr(this.scale[1]), 0, h - 1 * u);
    }
  }

  series(ctx, xs, ys, base, edge, color, alpha, u) {
    const g = ctx.createLinearGradient(0, edge, 0, base);
    g.addColorStop(0, css(color, alpha));
    g.addColorStop(1, css(color, 0.02));
    ctx.beginPath();
    traceArea(ctx, xs, ys, base);
    ctx.fillStyle = g;
    ctx.fill();
    ctx.beginPath();
    traceLine(ctx, xs, ys);
    ctx.strokeStyle = css(color, 0.9);
    ctx.lineWidth = 1.4 * u;
    ctx.lineJoin = 'round';
    ctx.stroke();
  }

  dot(ctx, x, y, color, u) {
    ctx.beginPath();
    ctx.arc(x, y, 6 * u, 0, TAU);
    ctx.fillStyle = css(color, 0.16);
    ctx.fill();
    ctx.beginPath();
    ctx.arc(x, y, 2.4 * u, 0, TAU);
    ctx.fillStyle = css(color, 1);
    ctx.fill();
  }
}
