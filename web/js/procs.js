// Processes: the busiest applications (processes grouped by name), re-sorting with motion.

import { setText, clamp, css, memStr, SLATE } from './util.js';

const ROWS = 8;

export class ProcModule {
  constructor(root, ui) {
    this.ui = ui;
    this.hz = 1; // DOM rows animate with CSS; nothing to draw per frame
    this.$ = { sub: root.querySelector('#proc-sub'), right: root.querySelector('#proc-right'), list: root.querySelector('#plist') };
    this.rows = new Map();
    this.last = null;
  }

  init() {
    for (const row of this.rows.values()) row.el.remove();
    this.rows.clear();
    this.last = null;
  }

  update(s, state) {
    const c = s.cpu || {};
    setText(this.$.sub, c.running != null ? `${c.running} running${c.blocked ? ` · ${c.blocked} blocked` : ''}` : '');
    const p = state.slow.procs;
    if (!p || p === this.last) return;
    this.last = p;
    setText(this.$.right, `${p.total} tasks · ${p.threads.toLocaleString()} threads`);

    // Rank by CPU in ~13% buckets and keep the previous order within a bucket, so near-equal apps
    // don't trade places every update.
    const prev = this.rank || new Map();
    const bucket = (v) => Math.round(Math.log(v + 0.05) * 8);
    const top = [...p.groups]
      .sort((a, b) => bucket(b.cpu) - bucket(a.cpu) || (prev.get(a.name) ?? 99) - (prev.get(b.name) ?? 99) || b.mem - a.mem)
      .slice(0, ROWS);
    this.rank = new Map(top.map((g, i) => [g.name, i]));
    const rowH = this.$.list.clientHeight / ROWS;
    this.$.list.style.setProperty('--row-h', `${rowH}px`);
    const full = Math.max(4, top[0]?.cpu || 0);
    const keep = new Set();
    top.forEach((g, i) => {
      keep.add(g.name);
      let row = this.rows.get(g.name);
      if (!row) {
        row = this.makeRow(g.name);
        row.el.style.transform = `translateY(${(i + 0.5) * rowH}px)`;
        row.el.style.opacity = '0';
        this.$.list.append(row.el);
        row.el.getBoundingClientRect(); // commit the start state so the entry animates
        this.rows.set(g.name, row);
      }
      row.el.style.transform = `translateY(${i * rowH}px)`;
      row.el.style.opacity = '1';
      setText(row.count, g.count > 1 ? `×${g.count}` : '');
      setText(row.cpu, g.cpu >= 10 ? `${g.cpu.toFixed(0)}%` : `${g.cpu.toFixed(1)}%`);
      row.bar.style.width = `${clamp(g.cpu / full) * 100}%`;
      setText(row.mem, g.mem > 0 ? memStr(g.mem) : '—');
      row.dot.style.background = css(this.ui.colors.get(g.name) || SLATE);
    });
    for (const [name, row] of this.rows) {
      if (keep.has(name)) continue;
      this.rows.delete(name);
      row.el.style.opacity = '0';
      setTimeout(() => row.el.remove(), 700);
    }
  }

  makeRow(name) {
    const el = document.createElement('div');
    el.className = 'prow';
    el.innerHTML = '<div class="pn"><i></i><b></b><em></em></div><div class="pc"><div class="bar"><i></i></div><span></span></div><div class="pm"></div>';
    el.querySelector('b').textContent = name;
    return {
      el,
      dot: el.querySelector('.pn i'),
      count: el.querySelector('em'),
      bar: el.querySelector('.bar > i'),
      cpu: el.querySelector('.pc span'),
      mem: el.querySelector('.pm'),
    };
  }

  frame() {}
}
