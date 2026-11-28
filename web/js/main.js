// Orbitop: connects to the telemetry stream and drives every module from one frame loop.
//
// URL parameters:
//   fps=30        repaint rate of the whole page (graphs and background run at a fraction of it)
//   top=0         extra top margin in px (e.g. to clear a top panel when used as a wallpaper)
//   bottom=0      extra bottom margin in px (e.g. to clear a bottom panel)
//   gpu=0         which GPU the Graphics panel shows (0 = the biggest)
//   private=1     hide the host name and IP addresses, e.g. for screenshots (in a browser: press P)
//   mode=browser  free-form tag reported back to the server (the wallpaper sends "wallpaper")

import { Background } from './bg.js';
import { CpuModule } from './cpu.js';
import { GpuModule } from './gpu.js';
import { MemModule } from './mem.js';
import { NetModule } from './net.js';
import { DiskModule } from './disk.js';
import { ProcModule } from './procs.js';
import { Header } from './header.js';
import { GroupColors, PALETTE, clamp } from './util.js';

const params = new URLSearchParams(location.search);
const cfg = {
  fps: clamp(Number(params.get('fps')) || 30, 5, 240),
  top: Math.max(0, Number(params.get('top')) || 0),
  bottom: Math.max(0, Number(params.get('bottom')) || 0),
  mode: params.get('mode') || 'browser',
  gpu: Math.max(0, Math.floor(Number(params.get('gpu')) || 0)),
  private: params.get('private') === '1',
};
document.documentElement.style.setProperty('--inset-top', `${cfg.top}px`);
document.documentElement.style.setProperty('--inset-bottom', `${cfg.bottom}px`);

const state = { info: null, history: [], slow: {}, latest: null };
const ui = { u: 1, now: Date.now() / 1000, interval: 0.5, state, colors: new GroupColors(PALETTE), gpuIndex: 0, private: cfg.private };
const measureUnit = () => (ui.u = parseFloat(getComputedStyle(document.documentElement).fontSize) / 16 || 1);
measureUnit();

const errors = [];
function report(err) {
  const msg = String(err?.stack || err?.message || err).slice(0, 300);
  if (!errors.includes(msg)) errors.push(msg);
  if (errors.length > 8) errors.shift();
}
addEventListener('error', (e) => report(e.error || e.message));
addEventListener('unhandledrejection', (e) => report(e.reason));
const guard = (fn) => {
  try {
    fn();
  } catch (err) {
    report(err);
    console.error(err);
  }
};

const header = new Header(document.getElementById('top'), ui);
const modules = [
  new MemModule(document.getElementById('mem'), ui),
  new CpuModule(document.getElementById('cpu'), ui),
  new GpuModule(document.getElementById('gpu'), ui),
  new DiskModule(document.getElementById('disk'), ui),
  new NetModule(document.getElementById('net'), ui),
  new ProcModule(document.getElementById('procs'), ui),
];
const bg = new Background(document.getElementById('bg'));
window.orbitop = { state, ui, modules, bg, cfg }; // handle for debugging from devtools
document.fonts?.load(`600 10px "Orbitop Mono"`); // used only on canvases, so the page won't load it by itself

function refresh() {
  if (!state.latest) return;
  guard(() => header.update(state.latest, state));
  for (const m of modules) guard(() => m.update(state.latest, state));
}
addEventListener('keydown', (e) => {
  if (e.key.toLowerCase() !== 'p' || e.ctrlKey || e.metaKey || e.altKey) return;
  ui.private = !ui.private;
  header.renderHost();
  refresh();
});

addEventListener('resize', () => {
  measureUnit();
  bg.layout();
});

let build = null;
function applySlow(slow) {
  if (!slow) return;
  // The server fingerprints the dashboard files; pick up edits (or a reinstall) automatically.
  if (slow.build) {
    if (build && slow.build !== build) location.reload();
    build = slow.build;
  }
  Object.assign(state.slow, slow);
  // Give the apps that matter most right now a stable colour, shared by every module.
  const groups = state.slow.procs?.groups || [];
  const byMem = [...groups].sort((a, b) => b.mem - a.mem).slice(0, 5).map((g) => g.name);
  const byVram = (state.slow.gpuProcs?.[String(ui.gpuIndex)] || []).slice(0, 3).map((g) => g.name);
  const byCpu = [...groups].sort((a, b) => b.cpu - a.cpu).slice(0, 6).map((g) => g.name);
  ui.colors.assign([...byMem, ...byVram, ...byCpu].filter((n) => n !== 'kernel'));
}

function connect() {
  const es = new EventSource('/api/stream');
  es.addEventListener('hello', (e) => {
    const d = JSON.parse(e.data);
    state.info = d.info;
    state.history = d.history || [];
    state.slow = {};
    applySlow(d.slow);
    ui.interval = d.info.interval || 0.5;
    ui.gpuIndex = d.info.gpus?.[cfg.gpu] ? cfg.gpu : 0;
    state.latest = state.history[state.history.length - 1] || null;
    header.init(state);
    header.setConnected(true);
    for (const m of modules) guard(() => m.init(state));
    refresh();
    requestAnimationFrame(() => bg.layout());
  });
  es.onmessage = (e) => {
    if (!state.info) return;
    const s = JSON.parse(e.data);
    if (s.slow) {
      applySlow(s.slow);
      delete s.slow;
    }
    state.history.push(s);
    const max = Math.ceil((state.info.historySeconds || 180) / ui.interval) + 8;
    if (state.history.length > max) state.history.splice(0, state.history.length - max);
    state.latest = s;
    header.setConnected(true);
    guard(() => header.update(s, state));
    for (const m of modules) guard(() => m.update(s, state));
  };
  es.onerror = () => {
    header.setConnected(false);
    // The browser retries a dropped stream by itself, but gives up on a bad response; start over then.
    if (es.readyState === EventSource.CLOSED) setTimeout(connect, 3000);
  };
}
connect();

function activity() {
  const s = state.latest;
  if (!s) return null;
  const log = (v, lo, hi) => clamp(Math.log1p((v || 0) / lo) / Math.log1p(hi / lo));
  const disk = (s.disk || []).reduce((a, d) => a + d.read + d.write, 0);
  return {
    cpu: (s.cpu?.usage ?? 0) / 100,
    gpu: (s.gpu?.[ui.gpuIndex]?.util ?? 0) / 100,
    mem: s.mem ? s.mem.used / s.mem.total : 0,
    net: log((s.net?.rx || 0) + (s.net?.tx || 0), 2e4, 1.25e8),
    disk: log(disk, 1e5, 3e9),
  };
}

// One shared tick at ?fps (default 30). Every repaint the page produces is re-composited by the
// browser engine and, as a wallpaper, by plasmashell and KWin too - so all drawing happens on the
// same ticks, and slow things (graphs scrolling a few px/s, the nebula) only on every Nth tick.
let last = performance.now();
let acc = 0;
let tick = 0;
let frames = 0;
let fpsSince = last;
let fps = 0;
const every = (hz) => Math.max(1, Math.round(cfg.fps / Math.min(cfg.fps, hz || cfg.fps)));
function frame(now) {
  requestAnimationFrame(frame);
  acc += Math.min(0.25, (now - last) / 1000);
  last = now;
  if (acc + 0.004 < 1 / cfg.fps) return;
  const dt = Math.min(0.25, acc);
  acc = 0;
  tick++;
  ui.now = Date.now() / 1000;
  guard(() => header.frame(dt));
  if (state.info) {
    for (const m of modules) {
      m.acc = (m.acc || 0) + dt;
      if (tick % every(m.hz) !== 0) continue;
      const step = Math.min(0.5, m.acc);
      m.acc = 0;
      guard(() => m.frame(step));
    }
  }
  bg.acc = (bg.acc || 0) + dt;
  if (tick % every(bg.maxFps) === 0) {
    const step = bg.acc;
    bg.acc = 0;
    guard(() => bg.frame(step, now / 1000, activity()));
  }
  frames++;
  if (now - fpsSince >= 2000) {
    fps = (frames * 1000) / (now - fpsSince);
    frames = 0;
    fpsSince = now;
  }
}
requestAnimationFrame(frame);

// Tell the server how this client is doing (visible at /api/clients) - handy when it runs
// headless inside the wallpaper.
const clientId = Math.random().toString(36).slice(2, 10);
function heartbeat() {
  fetch('/api/client', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      id: clientId,
      mode: cfg.mode,
      size: [innerWidth, innerHeight],
      dpr: devicePixelRatio,
      fps: Math.round(fps),
      fpsCap: cfg.fps,
      renderer: bg.renderer,
      gpu: ui.gpuIndex,
      private: ui.private,
      connected: !!state.info,
      userAgent: navigator.userAgent,
      errors,
    }),
  }).catch(() => {});
}
setTimeout(heartbeat, 4000);
setInterval(heartbeat, 15000);
