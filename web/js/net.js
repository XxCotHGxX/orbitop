// Network: current down/up, a mirrored 3-minute waveform, and the active interfaces.

import { MirrorWave, COLOR, setText, setHTML, rate, rateStr, esc } from './util.js';

const SECONDS = 180;
const KIND = { ethernet: 'eth', wifi: 'wi-fi', vpn: 'vpn' };

/** Compact bytes/s for the interface rows: "512", "6.7k", "1.2M". */
function brief(n) {
  if (!n) return '0';
  const units = ['', 'k', 'M', 'G'];
  let i = 0;
  while (n >= 999.5 && i < units.length - 1) {
    n /= 1000;
    i++;
  }
  return `${n >= 10 || i === 0 ? n.toFixed(0) : n.toFixed(1)}${units[i]}`;
}

export class NetModule {
  constructor(root, ui) {
    this.ui = ui;
    this.hz = 15; // the 3-minute window scrolls ~4 px/s
    const q = (s) => root.querySelector(s);
    this.$ = {
      sub: q('#net-sub'), right: q('#net-right'), down: q('#net-down'), downU: q('#net-down-u'),
      up: q('#net-up'), upU: q('#net-up-u'), peak: q('#net-peak'), ifaces: q('#ifaces'),
    };
    this.wave = new MirrorWave(q('#net-wave'), ui, {
      top: COLOR.net,
      bottom: COLOR.white,
      floor: 64e3,
      seconds: SECONDS,
      get: (s) => [s.net?.rx, s.net?.tx],
    });
  }

  init() {}

  update(s, state) {
    const n = s.net;
    if (!n) return;
    const [dv, du] = rate(n.rx);
    const [uv, uu] = rate(n.tx);
    setText(this.$.down, dv);
    setText(this.$.downU, du);
    setText(this.$.up, uv);
    setText(this.$.upU, uu);

    let peakRx = 0;
    let peakTx = 0;
    for (const h of state.history) {
      peakRx = Math.max(peakRx, h.net?.rx || 0);
      peakTx = Math.max(peakTx, h.net?.tx || 0);
    }
    setText(this.$.peak, `peak ↓ ${rateStr(peakRx)}  ↑ ${rateStr(peakTx)}`);

    const slow = state.slow.net || {};
    setText(this.$.right, slow.tcp != null ? `${slow.tcp} tcp connections` : '');
    const details = new Map((slow.ifaces || []).map((i) => [i.name, i]));
    setText(this.$.sub, (n.ifaces || []).map((i) => i.name).join(' · '));
    setHTML(this.$.ifaces, (n.ifaces || []).slice(0, 4).map((i) => {
      const d = details.get(i.name) || {};
      const meta = [KIND[i.kind] || i.kind];
      if (d.speed) meta.push(d.speed >= 1000 ? `${d.speed / 1000} Gb/s` : `${d.speed} Mb/s`);
      if (d.signal != null) meta.push(`${Math.round(d.signal)} dBm`);
      const ip = this.ui.private ? '' : d.ipv4?.[0] || d.ipv6?.[0] || 'no address';
      return `<div class="iface ${esc(i.kind)}">
        <div class="t"><i></i><span>${esc(i.name)}</span><span class="m">${esc(meta.join(' · '))}</span></div>
        <div class="b"><span>${esc(ip)}</span><span class="io">↓${brief(i.rx)} ↑${brief(i.tx)}</span></div>
      </div>`;
    }).join(''));
  }

  frame(dt) {
    this.wave.draw(dt);
  }
}
