// Storage: per drive capacity, temperature and a read/write waveform.

import { MirrorWave, COLOR, setText, setHTML, rateStr, bytes, tempColor, css, esc, clamp } from './util.js';

const SECONDS = 180;

function shortModel(model) {
  return model
    .replace(/\bSSD\b\s*/i, '')
    .replace(/\s+[A-Z0-9-]{8,}$/, '') // trailing part numbers, e.g. "ZP1000CV30001"
    .replace(/\s+/g, ' ')
    .trim();
}

export class DiskModule {
  constructor(root, ui) {
    this.ui = ui;
    this.hz = 12;
    this.$ = { sub: root.querySelector('#disk-sub'), right: root.querySelector('#disk-right'), list: root.querySelector('#drives') };
    this.drives = [];
  }

  init(state) {
    this.$.list.replaceChildren();
    const mounts = state.slow.mounts || {};
    const isRoot = (d) => (mounts[d.name] || []).some((m) => m.path === '/');
    const disks = [...(state.info.disks || [])]
      .filter((d) => !d.removable || mounts[d.name])
      .sort((a, b) => isRoot(b) - isRoot(a) || b.size - a.size)
      .slice(0, 3);
    this.drives = disks.map((d) => {
      const el = document.createElement('div');
      el.className = 'drive';
      el.innerHTML = `
        <div class="drive-h"><span class="name">${esc(shortModel(d.model))}</span><span class="dev"></span><span class="temp"><i></i><span>—</span></span></div>
        <div class="cap"><div class="bar"><i></i></div><span class="s">—</span></div>
        <div class="io"><div class="canvas-box"><canvas></canvas></div>
          <div class="io-v"><div class="r"><b>R</b><span>—</span></div><div class="w"><b>W</b><span>—</span></div></div></div>`;
      this.$.list.append(el);
      const q = (s) => el.querySelector(s);
      return {
        name: d.name,
        $: { dev: q('.dev'), temp: q('.temp'), tempV: q('.temp span'), fill: q('.bar > i'), cap: q('.cap .s'), r: q('.r span'), w: q('.w span') },
        wave: new MirrorWave(q('canvas'), this.ui, {
          top: COLOR.disk,
          bottom: COLOR.white,
          floor: 1e6,
          seconds: SECONDS,
          labels: false,
          get: (s) => {
            const x = s.disk?.find((e) => e.name === d.name);
            return [x?.read, x?.write];
          },
        }),
      };
    });
    const total = disks.reduce((a, d) => a + d.size, 0);
    setText(this.$.sub, `${disks.length} drive${disks.length === 1 ? '' : 's'} · ${bytes(total, 1).join(' ')}`);
  }

  update(s, state) {
    let r = 0;
    let w = 0;
    const mounts = state.slow.mounts || {};
    for (const drive of this.drives) {
      const d = s.disk?.find((e) => e.name === drive.name);
      if (!d) continue;
      r += d.read;
      w += d.write;
      setText(drive.$.r, rateStr(d.read));
      setText(drive.$.w, rateStr(d.write));
      const temp = d.temp;
      drive.$.temp.style.color = css(tempColor(temp));
      setText(drive.$.tempV, temp == null ? '—' : `${Math.round(temp)}°`);
      const m = (mounts[drive.name] || [])[0];
      const paths = (mounts[drive.name] || []).map((x) => x.path).join(' ');
      setText(drive.$.dev, `${drive.name}${paths ? ` · ${paths}` : ''}`);
      if (m) {
        const frac = m.used / m.total;
        drive.$.fill.style.width = `${clamp(frac) * 100}%`;
        drive.$.fill.style.background = frac > 0.92 ? 'var(--crit)' : frac > 0.85 ? 'var(--warn)' : '';
        setHTML(drive.$.cap, `<b>${Math.round(frac * 100)}%</b> · ${bytes(m.total - m.used, 1).join(' ')} free of ${bytes(m.total, 1).join(' ')}`);
      } else {
        setText(drive.$.cap, 'not mounted');
      }
    }
    setText(this.$.right, `R ${rateStr(r)} · W ${rateStr(w)}`);
  }

  frame(dt) {
    for (const d of this.drives) d.wave.draw(dt);
  }
}
