// Header: identity, live thermals, combined CPU+GPU power, clock and uptime.

import { setText, setHTML, tempColor, css, esc } from './util.js';

function uptime(sec) {
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return `${m}m`;
}

export class Header {
  constructor(root, ui) {
    this.ui = ui;
    const q = (s) => root.querySelector(s);
    this.$ = { status: q('#status'), host: q('#host'), vitals: q('#vitals'), time: q('#time'), date: q('#date'), uptime: q('#uptime') };
    this.time = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });
    this.date = new Intl.DateTimeFormat(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
    this.boot = null;
    this.chips = new Map();
    this.orbit = root.querySelector('.mark .orbit');
    this.angle = 0;
    this.tick();
    setInterval(() => this.tick(), 1000);
  }

  /** The satellite in the logo orbits once every 40 s (driven by the shared tick, not CSS). */
  frame(dt) {
    this.angle = (this.angle + dt * 9) % 360;
    this.orbit?.setAttribute('transform', `rotate(${this.angle.toFixed(2)} 20 20)`);
  }

  init(state) {
    const i = (this.info = state.info);
    this.renderHost();
    this.boot = i.bootTime;
    this.$.vitals.replaceChildren();
    this.chips.clear();
    this.tick();
  }

  /** Host name, OS and kernel; screenshot mode leaves the host name out. */
  renderHost() {
    const i = this.info;
    if (i) setText(this.$.host, this.ui.private ? `${i.os} · ${i.kernel}` : `${i.host} · ${i.os} · ${i.kernel}`);
  }

  chip(key, label, sep = false) {
    let c = this.chips.get(key);
    if (!c) {
      const el = document.createElement('div');
      el.className = `vital${sep ? ' sep' : ''}`;
      el.innerHTML = '<div class="k"></div><div class="vv"><i class="vd"></i><span class="vn">—</span></div>';
      this.$.vitals.append(el);
      c = { el, label: el.querySelector('.k'), dot: el.querySelector('.vd'), value: el.querySelector('.vn') };
      this.chips.set(key, c);
    }
    setText(c.label, label);
    return c;
  }

  /** A temperature chip, created the first time the sensor reports something. */
  temp(key, label, t) {
    if (t == null && !this.chips.has(key)) return;
    const c = this.chip(key, label);
    setText(c.value, t == null ? '—' : `${Math.round(t)}°`);
    c.dot.style.color = css(tempColor(t));
  }

  update(s, state) {
    this.temp('cpu', 'CPU', s.cpu?.temp);
    // The GPU on the Graphics panel first; others (e.g. integrated graphics) only if they have a sensor.
    const gpus = s.gpu || [];
    const sel = this.ui.gpuIndex;
    const withTemp = gpus.filter((g, i) => g.temp != null || this.chips.has(`gpu${i}`)).length;
    const order = [sel, ...gpus.map((_, i) => i).filter((i) => i !== sel)];
    for (const i of order) {
      if (!gpus[i]) continue;
      const info = this.info?.gpus?.[i];
      const label = withTemp <= 1 || i === sel ? 'GPU' : info?.integrated ? 'iGPU' : `GPU ${i}`;
      this.temp(`gpu${i}`, label, gpus[i].temp);
    }
    const mounts = state.slow.mounts || {};
    for (const d of s.disk || []) {
      if (d.temp == null) continue;
      const m = (mounts[d.name] || [])[0];
      const label = !m ? d.name : m.path === '/' ? 'Root' : m.path.split('/').filter(Boolean).pop() || d.name;
      this.temp(`disk-${d.name}`, label, d.temp);
    }
    const sensors = s.sensors || [];
    const dimm = sensors.filter((x) => x.kind === 'DIMM' && x.temp != null);
    if (dimm.length) this.temp('ram', 'RAM', Math.max(...dimm.map((x) => x.temp)));
    for (const x of sensors) if (x.kind !== 'DIMM') this.temp(`s-${x.label}`, x.label, x.temp);

    const cpuW = s.cpu?.power;
    const gpuW = gpus.reduce((a, g) => a + (g.power || 0), 0);
    const gpuHas = gpus.some((g) => g.power != null);
    if (cpuW != null || gpuHas) {
      const c = this.chip('power', cpuW != null && gpuHas ? 'CPU + GPU' : cpuW != null ? 'CPU power' : 'GPU power', true);
      setText(c.value, `${Math.round((cpuW || 0) + gpuW)} W`);
      c.dot.style.color = 'var(--mem)';
      this.$.vitals.append(c.el); // keep it last
    }
  }

  tick() {
    const now = new Date();
    const parts = this.time.formatToParts(now);
    const main = parts.filter((p) => p.type !== 'dayPeriod').map((p) => p.value).join('').trim();
    const ap = parts.find((p) => p.type === 'dayPeriod')?.value;
    setHTML(this.$.time, `${esc(main)}${ap ? `<span class="ap">${esc(ap)}</span>` : ''}`);
    setText(this.$.date, this.date.format(now));
    if (this.boot) setText(this.$.uptime, `up ${uptime(Date.now() / 1000 - this.boot)}`);
  }

  setConnected(ok) {
    this.$.status.classList.toggle('off', !ok);
    document.getElementById('app').classList.toggle('offline', !ok);
  }
}
