// Memory: a 16x8 grid where each cell is 1/128 of RAM, coloured by the apps holding it,
// then reclaimable cache, then free. Fills column by column, so it reads like a bar.

import { Layer, clamp, damp, css, setText, setHTML, gib, memStr, bytesStr, SLATE, esc, COLOR } from './util.js';

const COLS = 16;
const ROWS = 8;
const N = COLS * ROWS;
const CACHE = [...COLOR.mem, 0.17];
const OTHER = [150, 158, 178, 0.5];
const FREE = [255, 255, 255, 0.045];

export class MemModule {
  constructor(root, ui) {
    this.ui = ui;
    const q = (s) => root.querySelector(s);
    this.$ = {
      sub: q('#mem-sub'), right: q('#mem-right'), used: q('#mem-used'), pct: q('#mem-pct'),
      avail: q('#mem-avail'), legend: q('#mem-legend'), swapFill: q('#swap-fill'), swapV: q('#swap-v'),
    };
    this.layer = new Layer(q('#mem-waffle'));
    this.layer.onresize = () => (this.dirty = true);
    this.cur = Array.from({ length: N }, () => [...FREE]);
    this.tgt = this.cur.map((c) => [...c]);
    this.used = 0;
    this.usedTarget = 0;
    this.ready = false;
  }

  init(state) {
    const m = state.info.memory;
    setText(this.$.sub, `${Math.round(m.total / 2 ** 30)} GiB${m.type ? ` · ${m.type}` : ''}`);
    this.dirty = true;
    this.ready = true;
  }

  update(s, state) {
    const m = s.mem;
    if (!this.ready || !m?.total) return;
    this.usedTarget = m.used / 2 ** 30;
    setText(this.$.pct, `${Math.round((m.used / m.total) * 100)}%`);
    setText(this.$.avail, `${gib(m.available, 0)} GiB`);

    const dimms = (s.sensors || []).filter((x) => x.kind === 'DIMM' && x.temp != null);
    setText(this.$.right, dimms.length ? `dimm ${dimms.map((d) => `${Math.round(d.temp)}°`).join(' ')}` : '');

    const z = (s.zram || [])[0];
    const swapFrac = m.swapTotal ? m.swapUsed / m.swapTotal : 0;
    this.$.swapFill.style.width = `${clamp(swapFrac) * 100}%`;
    let swapText = m.swapTotal ? `${bytesStr(m.swapUsed)} / ${gib(m.swapTotal, 0)} GiB` : 'none';
    if (z) swapText += ` · zram ${z.algo || ''}${z.orig > 2 ** 20 && z.compressed ? ` ×${(z.orig / z.compressed).toFixed(1)}` : ''}`;
    setText(this.$.swapV, swapText);

    this.assign(m, state.slow.procs?.groups || []);
  }

  assign(m, groups) {
    const per = m.total / N;
    const usedCells = Math.min(N, Math.round(m.used / per));
    const cacheCells = Math.min(N - usedCells, Math.round(m.cache / per));
    const top = groups.filter((g) => g.name !== 'kernel').sort((a, b) => b.mem - a.mem).slice(0, 5);
    const sum = top.reduce((a, g) => a + g.mem, 0);
    const scale = sum > m.used ? m.used / sum : 1;
    const tgt = [];
    const legend = [];
    let attributed = 0;
    for (const g of top) {
      const k = Math.min(Math.round((g.mem * scale) / per), usedCells - tgt.length);
      const col = this.ui.colors.get(g.name) || SLATE;
      for (let i = 0; i < k; i++) tgt.push([...col, 0.92]);
      if (k > 0 || legend.length < 3) {
        legend.push({ name: g.count > 1 ? `${g.name} ×${g.count}` : g.name, value: g.mem, col: [...col, 0.92] });
        attributed += g.mem * scale;
      }
    }
    while (tgt.length < usedCells) tgt.push(OTHER);
    for (let i = 0; i < cacheCells; i++) tgt.push(CACHE);
    while (tgt.length < N) tgt.push(FREE);
    this.tgt = tgt;

    legend.push({ name: 'other apps & kernel', value: Math.max(0, m.used - attributed), col: OTHER });
    legend.push({ name: 'cache', value: m.cache, col: CACHE });
    legend.push({ name: 'free', value: m.free, col: null });
    setHTML(this.$.legend, legend
      .slice(-8)
      .map((l) => `<div class="li"><i${l.col ? ` style="background:${css(l.col)}"` : ' class="ring"'}></i><span class="ln">${esc(l.name)}</span><span class="lv">${memStr(l.value)}</span></div>`)
      .join(''));
  }

  frame(dt) {
    if (!this.ready) return;
    this.used = damp(this.used, this.usedTarget, 0.35, dt);
    setText(this.$.used, this.used >= 100 ? this.used.toFixed(0) : this.used.toFixed(1));
    const k = 1 - Math.exp(-dt / 0.4);
    let moving = this.dirty;
    for (let i = 0; i < N; i++) {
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
    if (moving) this.draw();
  }

  draw() {
    this.dirty = false;
    const { ctx, w, h } = this.layer;
    const u = this.ui.u;
    const gap = 5 * u;
    const size = Math.max(2, Math.min((w - gap * (COLS - 1)) / COLS, (h - gap * (ROWS - 1)) / ROWS));
    const rad = Math.min(5 * u, size * 0.2);
    const oy = Math.max(0, (h - (size * ROWS + gap * (ROWS - 1))) / 2);
    ctx.clearRect(0, 0, w, h);
    for (let i = 0; i < N; i++) {
      const x = Math.floor(i / ROWS) * (size + gap);
      const y = oy + (i % ROWS) * (size + gap);
      const c = this.cur[i];
      ctx.beginPath();
      ctx.roundRect(x, y, size, size, rad);
      ctx.fillStyle = css(c);
      ctx.fill();
      if (c[3] < 0.08) {
        ctx.strokeStyle = 'rgba(200,215,240,0.07)';
        ctx.lineWidth = 1;
        ctx.stroke();
      }
    }
  }
}
