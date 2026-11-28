// Living background: a slow nebula whose glow pools behind each module and brightens with that
// subsystem's activity, plus a faint dot grid that catches the light. One fragment shader, WebGL1.

import { clamp, damp } from './util.js';

const VERT = `attribute vec2 a; void main() { gl_Position = vec4(a, 0.0, 1.0); }`;

const FRAG = `
precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform float uFlow;
uniform float uDot;
uniform vec3 uPos[6];
uniform vec3 uCol[6];

float hash(vec2 p) {
  vec3 p3 = fract(vec3(p.xyx) * 0.1031);
  p3 += dot(p3, p3.yzx + 33.33);
  return fract((p3.x + p3.y) * p3.z);
}
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
             mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x), u.y);
}
float fbm(vec2 p) {
  float v = 0.0, a = 0.5;
  mat2 r = mat2(0.8, -0.6, 0.6, 0.8);
  for (int i = 0; i < 5; i++) { v += a * noise(p); p = r * p * 2.03 + 7.31; a *= 0.5; }
  return v;
}

void main() {
  vec2 frag = gl_FragCoord.xy;
  vec2 uv = vec2(frag.x / uRes.x, 1.0 - frag.y / uRes.y);
  float aspect = uRes.x / uRes.y;
  vec2 p = vec2(uv.x * aspect, uv.y);

  float t = uFlow;
  vec2 q = vec2(fbm(p * 1.25 + vec2(0.0, t)), fbm(p * 1.25 + vec2(5.2, -0.8 * t)));
  float n = fbm(p * 1.7 + 1.9 * q + vec2(0.45 * t, -0.3 * t));
  float wisp = smoothstep(0.28, 0.92, n);

  vec3 col = vec3(0.012, 0.016, 0.026) + vec3(0.004, 0.007, 0.013) * (1.0 - uv.y);
  for (int i = 0; i < 6; i++) {
    vec2 d = (uv - uPos[i].xy) * vec2(aspect, 1.0);
    float g = exp(-dot(d, d) / (uPos[i].z * uPos[i].z));
    col += uCol[i] * g * (0.22 + 1.25 * wisp);
  }
  vec2 v = uv - 0.5;
  col *= 1.0 - dot(v, v) * 0.8;

  vec2 cell = mod(frag, uDot) - 0.5 * uDot;
  float px = uDot / 28.0;
  float dotMask = 1.0 - smoothstep(0.5 * px, 1.25 * px, length(cell));
  float lum = dot(col, vec3(0.3, 0.55, 0.15));
  col += dotMask * (0.016 + lum * 1.7) * vec3(0.78, 0.86, 1.0);

  col += (hash(frag + fract(uTime * 3.7) * 613.0) - 0.5) * (1.6 / 255.0);
  gl_FragColor = vec4(col, 1.0);
}`;

// module id -> glow colour (linear-ish rgb) and how strongly activity lights it
const GLOWS = [
  { id: 'mem', rgb: [1.0, 0.78, 0.43], base: 0.018, gain: 0.04, key: 'mem' },
  { id: 'cpu', rgb: [0.31, 0.89, 0.77], base: 0.032, gain: 0.13, key: 'cpu' },
  { id: 'gpu', rgb: [0.66, 0.55, 1.0], base: 0.026, gain: 0.13, key: 'gpu' },
  { id: 'disk', rgb: [0.61, 0.89, 0.48], base: 0.01, gain: 0.07, key: 'disk' },
  { id: 'net', rgb: [0.37, 0.71, 1.0], base: 0.015, gain: 0.1, key: 'net' },
  { id: 'procs', rgb: [1.0, 0.6, 0.76], base: 0.01, gain: 0.025, key: 'cpu' },
];

export class Background {
  constructor(canvas) {
    this.canvas = canvas;
    this.renderer = 'none';
    this.scale = 1;
    this.maxFps = 15; // the nebula drifts slowly; more frames would be invisible
    this.flow = 0;
    this.levels = GLOWS.map((g) => g.base);
    this.anchors = GLOWS.map(() => ({ x: 0.5, y: 0.5, r: 0.3 }));
    const gl = canvas.getContext('webgl', { alpha: false, antialias: false, depth: false, stencil: false, powerPreference: 'low-power' });
    this.gl = gl;
    if (!gl || !this.build(gl)) {
      this.gl = null;
      canvas.classList.add('nogl');
      return;
    }
    const dbg = gl.getExtension('WEBGL_debug_renderer_info');
    this.renderer = String(dbg ? gl.getParameter(dbg.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER));
    if (/swiftshader|llvmpipe|softpipe|software/i.test(this.renderer)) {
      this.scale = 0.4; // software GL: keep it cheap
      this.maxFps = 10;
    }
    canvas.addEventListener('webglcontextlost', (e) => e.preventDefault());
    canvas.addEventListener('webglcontextrestored', () => this.build(gl));
    addEventListener('resize', () => this.resize());
    this.resize();
  }

  build(gl) {
    const sh = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    };
    try {
      const prog = gl.createProgram();
      gl.attachShader(prog, sh(gl.VERTEX_SHADER, VERT));
      gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FRAG));
      gl.linkProgram(prog);
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
      gl.useProgram(prog);
      const buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      const loc = gl.getAttribLocation(prog, 'a');
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
      this.u = Object.fromEntries(['uRes', 'uTime', 'uFlow', 'uDot', 'uPos', 'uCol'].map((n) => [n, gl.getUniformLocation(prog, n)]));
      return true;
    } catch (err) {
      console.warn('background shader failed:', err);
      return false;
    }
  }

  resize() {
    if (!this.gl) return;
    const dpr = (window.devicePixelRatio || 1) * this.scale;
    this.canvas.width = Math.max(1, Math.round(innerWidth * dpr));
    this.canvas.height = Math.max(1, Math.round(innerHeight * dpr));
    this.dotPitch = 28 * dpr * (parseFloat(getComputedStyle(document.documentElement).fontSize) / 16 || 1);
    this.gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    this.layout();
  }

  /** Re-anchor the glows on the modules' current positions. */
  layout() {
    const W = innerWidth || 1;
    const H = innerHeight || 1;
    this.anchors = GLOWS.map((g) => {
      const el = document.getElementById(g.id);
      if (!el) return { x: 0.5, y: 0.5, r: 0.3 };
      const r = el.getBoundingClientRect();
      return { x: (r.left + r.width / 2) / W, y: (r.top + r.height / 2) / H, r: (Math.max(r.width, r.height) / H) * 0.52 };
    });
  }

  /** Called by the main loop at roughly maxFps; dt is the time since the previous call. */
  frame(dt, t, act) {
    if (!this.gl) return;
    const energy = act ? Math.max(act.cpu, act.gpu) : 0;
    this.flow += dt * (0.018 + 0.05 * energy);
    GLOWS.forEach((g, i) => {
      const target = g.base + g.gain * clamp(act?.[g.key] ?? 0);
      this.levels[i] = damp(this.levels[i], target, 1.2, dt);
    });
    const gl = this.gl;
    const pos = new Float32Array(18);
    const col = new Float32Array(18);
    GLOWS.forEach((g, i) => {
      const a = this.anchors[i];
      pos.set([a.x, a.y, a.r], i * 3);
      col.set(g.rgb.map((c) => c * this.levels[i]), i * 3);
    });
    gl.uniform2f(this.u.uRes, this.canvas.width, this.canvas.height);
    gl.uniform1f(this.u.uTime, t % 1000);
    gl.uniform1f(this.u.uFlow, this.flow);
    gl.uniform1f(this.u.uDot, this.dotPitch);
    gl.uniform3fv(this.u.uPos, pos);
    gl.uniform3fv(this.u.uCol, col);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
}
