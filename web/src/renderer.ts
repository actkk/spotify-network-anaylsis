// Draws the network with the graphics card: every person is one point, links are
// drawn only where they are asked for. Half a million points is one draw call.

export type Camera = { x: number; y: number; k: number }; // k = screen pixels per world unit
export type LineLayer = "view" | "focus" | "route";

const POINT_VS = `#version 300 es
in vec2 a_pos; in vec2 a_from; in float a_radius; in vec4 a_color;
uniform vec2 u_centre; uniform vec2 u_scale; uniform float u_px; uniform float u_min; uniform float u_max; uniform float u_dim; uniform float u_grow; uniform float u_t; uniform float u_glow; uniform float u_twinkle;
out vec4 v_color; out float v_size; out float v_glow;
void main() {
  // Each dot sets off a little later than the last, so a change of layout ripples through.
  float lag = fract(sin(float(gl_VertexID) * 12.9898) * 43758.5453);
  float t = clamp(u_t * 1.4 - lag * 0.4, 0.0, 1.0);
  t = t * t * (3.0 - 2.0 * t);
  vec2 pos = mix(a_from, a_pos, t);
  gl_Position = vec4((pos - u_centre) * u_scale, 0.0, 1.0);
  float size = clamp(a_radius * 2.0 * u_px * u_grow, u_min, u_max);
  // In the sky, small dots become soft stars that flicker a little.
  float star = u_glow * (1.0 - smoothstep(9.0, 20.0, size));
  size *= 1.0 + star * (1.5 + 0.35 * sin(u_twinkle * (1.2 + lag * 2.6) + lag * 60.0));
  v_glow = star;
  gl_PointSize = size; v_size = size;
  v_color = vec4(a_color.rgb, a_color.a * u_dim);
}`;
const POINT_FS = `#version 300 es
precision mediump float;
in vec4 v_color; in float v_size; in float v_glow; uniform float u_ring; out vec4 o;
void main() {
  float d = length(gl_PointCoord - 0.5) * 2.0;
  float edge = clamp(2.0 / v_size, 0.02, 0.9);
  float alpha = mix(1.0 - smoothstep(1.0 - edge, 1.0, d), exp(-d * d * 4.0) * 0.8 * (1.0 - smoothstep(0.8, 1.0, d)), v_glow);
  vec3 colour = v_color.rgb;
  if (u_ring > 0.0 && v_size > 7.0) { colour = mix(colour, vec3(1.0), smoothstep(0.72, 0.8, d) * 0.85); }
  o = vec4(colour, v_color.a * alpha);
  if (o.a < 0.004) discard;
}`;
// A ring that keeps spreading out from the chosen people.
const PULSE_VS = `#version 300 es
in vec2 a_pos; in float a_radius;
uniform vec2 u_centre; uniform vec2 u_scale; uniform float u_px; uniform float u_phase; uniform float u_dpr; uniform float u_max;
out float v_fade;
void main() {
  gl_Position = vec4((a_pos - u_centre) * u_scale, 0.0, 1.0);
  float body = max(a_radius * 2.0 * u_px, 40.0 * u_dpr);
  float size = min(body + u_phase * 70.0 * u_dpr, u_max);
  gl_PointSize = size; v_fade = 1.0 - u_phase;
}`;
const PULSE_FS = `#version 300 es
precision mediump float;
in float v_fade; uniform vec3 u_color; out vec4 o;
void main() {
  float d = length(gl_PointCoord - 0.5) * 2.0;
  float ring = smoothstep(0.82, 0.9, d) * (1.0 - smoothstep(0.94, 1.0, d));
  o = vec4(u_color, ring * v_fade * 0.75);
  if (o.a < 0.004) discard;
}`;
const STAR_VS = `#version 300 es
in vec3 a_star; uniform vec2 u_shift; uniform float u_dpr; uniform float u_twinkle; out float v_light;
void main() {
  vec2 at = fract(a_star.xy + u_shift * (0.25 + a_star.z * 0.75));
  gl_Position = vec4(at * 2.0 - 1.0, 0.0, 1.0);
  float flicker = 0.75 + 0.25 * sin(u_twinkle * (0.6 + a_star.z * 2.4) + a_star.z * 90.0);
  gl_PointSize = (1.0 + a_star.z * a_star.z * 2.6) * u_dpr;
  v_light = (0.15 + a_star.z * 0.6) * flicker;
}`;
const STAR_FS = `#version 300 es
precision mediump float;
in float v_light; out vec4 o;
void main() {
  float d = length(gl_PointCoord - 0.5) * 2.0;
  o = vec4(0.82, 0.88, 1.0, v_light * (1.0 - smoothstep(0.3, 1.0, d)));
}`;
const LINE_VS = `#version 300 es
in vec2 a_from; in vec2 a_to; in vec2 a_corner;
uniform vec2 u_centre; uniform vec2 u_scale; uniform vec2 u_pixel; uniform float u_width;
out float v_across; out float v_along;
void main() {
  vec2 from = (a_from - u_centre) * u_scale; vec2 to = (a_to - u_centre) * u_scale;
  vec2 dir = (to - from) / u_pixel; float len = max(length(dir), 1e-6);
  vec2 normal = vec2(-dir.y, dir.x) / len;
  vec2 at = mix(from, to, a_corner.x) + normal * a_corner.y * u_width * 0.5 * u_pixel;
  v_across = a_corner.y; v_along = a_corner.x * len; gl_Position = vec4(at, 0.0, 1.0);
}`;
const LINE_FS = `#version 300 es
precision mediump float;
in float v_across; in float v_along; uniform vec4 u_color; uniform float u_flow; uniform float u_time; out vec4 o;
void main() {
  float alpha = u_color.a * (1.0 - smoothstep(0.55, 1.0, abs(v_across)));
  // Light running along the line, in the direction of travel.
  if (u_flow > 0.0) { alpha *= 0.4 + 0.6 * smoothstep(0.35, 0.65, fract((v_along - u_time * 90.0 * u_flow) / (46.0 * u_flow))); }
  o = vec4(u_color.rgb, alpha);
}`;

function program(gl: WebGL2RenderingContext, vs: string, fs: string): WebGLProgram {
  const make = (type: number, source: string) => {
    const shader = gl.createShader(type)!;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader) || "shader");
    return shader;
  };
  const prog = gl.createProgram()!;
  gl.attachShader(prog, make(gl.VERTEX_SHADER, vs));
  gl.attachShader(prog, make(gl.FRAGMENT_SHADER, fs));
  gl.linkProgram(prog);
  if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog) || "link");
  return prog;
}

type PointSet = { vao: WebGLVertexArrayObject; count: number; buffers: WebGLBuffer[] };
type LineSet = { vao: WebGLVertexArrayObject; count: number; buffer: WebGLBuffer; color: number[]; width: number; flow: boolean };

const GRID = 256;

export class Renderer {
  camera: Camera = { x: 0, y: 0, k: 1 };
  xy: Float32Array = new Float32Array(0);
  radius: Float32Array = new Float32Array(0);
  count = 0;
  onCamera: (() => void)[] = [];
  onSettle: (() => void)[] = [];
  /** How faint everybody else becomes while some people are picked out. */
  dimTo = 0.16;
  /** Draw the dots as glowing stars over a starry background. */
  glow = false;
  private starProgram!: WebGLProgram;
  private stars!: WebGLVertexArrayObject;
  /** Called when the dots have finished moving to a new layout. */
  onArrive: (() => void)[] = [];
  private gl: WebGL2RenderingContext;
  private pointProgram: WebGLProgram;
  private lineProgram: WebGLProgram;
  private pulseProgram: WebGLProgram;
  private pulse: { vao: WebGLVertexArrayObject; buffers: WebGLBuffer[]; count: number } | null = null;
  private from: Float32Array = new Float32Array(0);
  private morphStart = 0;
  private morphMs = 0;
  private dim = 1;
  private lastPaint = 0;
  private base: PointSet | null = null;
  private bright: PointSet | null = null;
  private lines: Partial<Record<LineLayer, LineSet>> = {};
  private corner: WebGLBuffer;
  private colors: Uint8Array = new Uint8Array(0);
  private frame = 0;
  private settle = 0;
  private fly = 0;
  private maxPoint = 64;
  private cellStart = new Int32Array(0);
  private cellItems = new Int32Array(0);
  private bounds = [0, 0, 1, 1];
  private maxRadius = 1;
  minK = 0.01;
  maxK = 45;

  constructor(public canvas: HTMLCanvasElement) {
    const gl = canvas.getContext("webgl2", { antialias: true, alpha: false, powerPreference: "high-performance" });
    if (!gl) throw new Error("This browser cannot use WebGL 2, which the picture needs.");
    this.gl = gl;
    this.pointProgram = program(gl, POINT_VS, POINT_FS);
    this.lineProgram = program(gl, LINE_VS, LINE_FS);
    this.pulseProgram = program(gl, PULSE_VS, PULSE_FS);
    this.starProgram = program(gl, STAR_VS, STAR_FS);
    this.stars = gl.createVertexArray()!;
    gl.bindVertexArray(this.stars);
    const sky = new Float32Array(1400 * 3);
    let seed = 12345;
    for (let k = 0; k < sky.length; k++) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      sky[k] = seed / 4294967296;
      if (k % 3 === 2) sky[k] = sky[k] ** 3; // most stars are faint
    }
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, sky, gl.STATIC_DRAW);
    const starAt = gl.getAttribLocation(this.starProgram, "a_star");
    gl.enableVertexAttribArray(starAt);
    gl.vertexAttribPointer(starAt, 3, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);
    this.maxPoint = (gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE) as Float32Array)[1] || 64;
    this.corner = gl.createBuffer()!;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.corner);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([0, -1, 1, -1, 0, 1, 0, 1, 1, -1, 1, 1]), gl.STATIC_DRAW);
    gl.enable(gl.BLEND);
    gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    new ResizeObserver(() => this.draw()).observe(canvas);
  }

  // ---- data -------------------------------------------------------------
  /**
   * Give the picture its people. With the same number of people as before the dots
   * travel from where they were; otherwise they spread out from the middle.
   */
  setNodes(xy: Float32Array, radius: Float32Array, colors: Uint8Array, ms = 1300) {
    if (this.xy.length === xy.length && this.count) {
      this.from = this.xy;
    } else {
      this.from = new Float32Array(xy.length);
      for (let k = 0; k < xy.length; k++) this.from[k] = xy[k] * 0.04;
    }
    this.morphStart = performance.now();
    this.morphMs = ms;
    this.xy = xy;
    this.radius = radius;
    this.count = radius.length;
    this.colors = colors;
    this.base = this.points(xy, radius, colors, this.base, this.from);
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity, maxR = 0;
    for (let i = 0; i < this.count; i++) {
      const x = xy[2 * i], y = xy[2 * i + 1];
      if (x < minX) minX = x;
      if (x > maxX) maxX = x;
      if (y < minY) minY = y;
      if (y > maxY) maxY = y;
      if (radius[i] > maxR) maxR = radius[i];
    }
    if (!this.count) [minX, minY, maxX, maxY] = [0, 0, 1, 1];
    this.bounds = [minX, minY, Math.max(maxX - minX, 1e-6), Math.max(maxY - minY, 1e-6)];
    this.maxRadius = maxR;
    // A grid of buckets, so finding the person under the cursor never scans everybody.
    const cell = new Int32Array(this.count);
    const start = new Int32Array(GRID * GRID + 1);
    for (let i = 0; i < this.count; i++) {
      const c = this.cellOf(xy[2 * i], xy[2 * i + 1]);
      cell[i] = c;
      start[c + 1]++;
    }
    for (let c = 0; c < GRID * GRID; c++) start[c + 1] += start[c];
    const fill = start.slice(0, GRID * GRID);
    const items = new Int32Array(this.count);
    for (let i = 0; i < this.count; i++) items[fill[cell[i]]++] = i;
    this.cellStart = start;
    this.cellItems = items;
    this.draw();
  }

  setColors(colors: Uint8Array) {
    this.colors = colors;
    if (!this.base) return;
    const gl = this.gl;
    gl.bindBuffer(gl.ARRAY_BUFFER, this.base.buffers[2]);
    gl.bufferData(gl.ARRAY_BUFFER, colors, gl.STATIC_DRAW);
    this.draw();
  }

  /** People to draw at full strength on top; everybody else fades. Null shows everybody normally. */
  setHighlight(indices: ArrayLike<number> | null) {
    if (!indices) {
      this.bright = this.release(this.bright);
      this.draw();
      return;
    }
    const n = indices.length;
    const xy = new Float32Array(n * 2), radius = new Float32Array(n), colors = new Uint8Array(n * 4);
    for (let j = 0; j < n; j++) {
      const i = indices[j];
      xy[2 * j] = this.xy[2 * i];
      xy[2 * j + 1] = this.xy[2 * i + 1];
      radius[j] = this.radius[i];
      colors.set(this.colors.subarray(4 * i, 4 * i + 3), 4 * j);
      colors[4 * j + 3] = 255;
    }
    this.bright = this.points(xy, radius, colors, this.bright);
    this.draw();
  }

  /** Straight links between pairs of people: `pairs` is [a0, b0, a1, b1, ...]. */
  setLines(layer: LineLayer, pairs: ArrayLike<number> | null, color: number[] = [1, 1, 1, 0.3], width = 1, flow = false) {
    const gl = this.gl;
    const old = this.lines[layer];
    if (!pairs || !pairs.length) {
      if (old) {
        gl.deleteVertexArray(old.vao);
        gl.deleteBuffer(old.buffer);
        delete this.lines[layer];
      }
      this.draw();
      return;
    }
    const segments = pairs.length >> 1;
    const data = new Float32Array(segments * 4);
    for (let s = 0; s < segments; s++) {
      const a = pairs[2 * s], b = pairs[2 * s + 1];
      data[4 * s] = this.xy[2 * a];
      data[4 * s + 1] = this.xy[2 * a + 1];
      data[4 * s + 2] = this.xy[2 * b];
      data[4 * s + 3] = this.xy[2 * b + 1];
    }
    const vao = old?.vao ?? gl.createVertexArray()!;
    const buffer = old?.buffer ?? gl.createBuffer()!;
    gl.bindVertexArray(vao);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
    const from = gl.getAttribLocation(this.lineProgram, "a_from");
    const to = gl.getAttribLocation(this.lineProgram, "a_to");
    const corner = gl.getAttribLocation(this.lineProgram, "a_corner");
    gl.enableVertexAttribArray(from);
    gl.vertexAttribPointer(from, 2, gl.FLOAT, false, 16, 0);
    gl.vertexAttribDivisor(from, 1);
    gl.enableVertexAttribArray(to);
    gl.vertexAttribPointer(to, 2, gl.FLOAT, false, 16, 8);
    gl.vertexAttribDivisor(to, 1);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.corner);
    gl.enableVertexAttribArray(corner);
    gl.vertexAttribPointer(corner, 2, gl.FLOAT, false, 0, 0);
    gl.bindVertexArray(null);
    this.lines[layer] = { vao, buffer, count: segments, color, width, flow };
    this.draw();
  }

  /** People to draw spreading rings around (the chosen person, the ends of a route). */
  setPulse(indices: ArrayLike<number> | null) {
    const gl = this.gl;
    if (!indices || !indices.length) {
      if (this.pulse) {
        gl.deleteVertexArray(this.pulse.vao);
        this.pulse.buffers.forEach((b) => gl.deleteBuffer(b));
        this.pulse = null;
      }
      this.draw();
      return;
    }
    const n = indices.length;
    const xy = new Float32Array(n * 2), radius = new Float32Array(n);
    for (let j = 0; j < n; j++) {
      xy[2 * j] = this.xy[2 * indices[j]];
      xy[2 * j + 1] = this.xy[2 * indices[j] + 1];
      radius[j] = this.radius[indices[j]];
    }
    const set = this.pulse ?? { vao: gl.createVertexArray()!, buffers: [gl.createBuffer()!, gl.createBuffer()!], count: 0 };
    gl.bindVertexArray(set.vao);
    const bind = (buffer: WebGLBuffer, data: Float32Array, name: string, size: number) => {
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
      const location = gl.getAttribLocation(this.pulseProgram, name);
      gl.enableVertexAttribArray(location);
      gl.vertexAttribPointer(location, size, gl.FLOAT, false, 0, 0);
    };
    bind(set.buffers[0], xy, "a_pos", 2);
    bind(set.buffers[1], radius, "a_radius", 1);
    gl.bindVertexArray(null);
    set.count = n;
    this.pulse = set;
    this.draw();
  }

  get moving(): boolean {
    return this.morphMs > 0;
  }

  private points(xy: Float32Array, radius: Float32Array, colors: Uint8Array, old: PointSet | null, from: Float32Array = xy): PointSet {
    const gl = this.gl;
    const set = old ?? { vao: gl.createVertexArray()!, count: 0, buffers: [gl.createBuffer()!, gl.createBuffer()!, gl.createBuffer()!, gl.createBuffer()!] };
    gl.bindVertexArray(set.vao);
    const bind = (buffer: WebGLBuffer, data: ArrayBufferView, name: string, size: number, type: number, normalised: boolean) => {
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
      const location = gl.getAttribLocation(this.pointProgram, name);
      gl.enableVertexAttribArray(location);
      gl.vertexAttribPointer(location, size, type, normalised, 0, 0);
    };
    bind(set.buffers[0], xy, "a_pos", 2, gl.FLOAT, false);
    bind(set.buffers[1], radius, "a_radius", 1, gl.FLOAT, false);
    bind(set.buffers[2], colors, "a_color", 4, gl.UNSIGNED_BYTE, true);
    bind(set.buffers[3], from, "a_from", 2, gl.FLOAT, false);
    gl.bindVertexArray(null);
    set.count = radius.length;
    return set;
  }

  private release(set: PointSet | null): null {
    if (set) {
      this.gl.deleteVertexArray(set.vao);
      set.buffers.forEach((b) => this.gl.deleteBuffer(b));
    }
    return null;
  }

  // ---- camera -----------------------------------------------------------
  get size(): [number, number] {
    return [this.canvas.clientWidth, this.canvas.clientHeight];
  }

  fitAll(animate = false) {
    const [minX, minY, w, h] = this.bounds;
    const [width, height] = this.size;
    this.minK = Math.min((width - 60) / w, (height - 60) / h) * 0.5;
    this.fitBox(minX, minY, minX + w, minY + h, animate, 30);
  }

  /** Bring a box into view. `right` is how many pixels on the right are covered by a panel. */
  fitBox(x0: number, y0: number, x1: number, y1: number, animate = true, pad = 120, right = 0) {
    const [w, h] = this.size;
    const room = Math.max(w - pad * 2 - right, 80);
    const raw = Math.min(room / Math.max(x1 - x0, 1e-6), (h - pad * 2) / Math.max(y1 - y0, 1e-6));
    const k = Math.min(Math.max(raw, this.minK || 1e-4), 22);
    const target = { x: (x0 + x1) / 2 + right / 2 / k, y: (y0 + y1) / 2, k };
    if (animate) this.flyTo(target);
    else this.setCamera(target);
  }

  fitPeople(indices: ArrayLike<number>, pad = 140, right = 0) {
    if (!indices.length) return;
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let j = 0; j < indices.length; j++) {
      const x = this.xy[2 * indices[j]], y = this.xy[2 * indices[j] + 1];
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      if (y > y1) y1 = y;
    }
    const grow = Math.max((x1 - x0) * 0.08, 3);
    this.fitBox(x0 - grow, y0 - grow, x1 + grow, y1 + grow, true, pad, right);
  }

  setCamera(camera: Camera) {
    this.camera = { ...camera, k: Math.min(Math.max(camera.k, this.minK), this.maxK) };
    this.draw();
    this.onCamera.forEach((f) => f());
    clearTimeout(this.settle);
    this.settle = window.setTimeout(() => this.onSettle.forEach((f) => f()), 220);
  }

  flyTo(target: Camera, ms = 650) {
    cancelAnimationFrame(this.fly);
    const from = { ...this.camera };
    const began = performance.now();
    const step = (now: number) => {
      const t = Math.min(1, (now - began) / ms);
      const e = t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
      this.setCamera({
        x: from.x + (target.x - from.x) * e,
        y: from.y + (target.y - from.y) * e,
        k: Math.exp(Math.log(from.k) + (Math.log(target.k) - Math.log(from.k)) * e),
      });
      if (t < 1) this.fly = requestAnimationFrame(step);
    };
    this.fly = requestAnimationFrame(step);
  }

  zoomAt(px: number, py: number, factor: number) {
    cancelAnimationFrame(this.fly);
    const [wx, wy] = this.toWorld(px, py);
    const k = Math.min(Math.max(this.camera.k * factor, this.minK), this.maxK);
    const [w, h] = this.size;
    this.setCamera({ x: wx - (px - w / 2) / k, y: wy + (py - h / 2) / k, k });
  }

  panBy(dx: number, dy: number) {
    cancelAnimationFrame(this.fly);
    this.setCamera({ x: this.camera.x - dx / this.camera.k, y: this.camera.y + dy / this.camera.k, k: this.camera.k });
  }

  toWorld(px: number, py: number): [number, number] {
    const [w, h] = this.size;
    return [this.camera.x + (px - w / 2) / this.camera.k, this.camera.y - (py - h / 2) / this.camera.k];
  }

  toScreen(i: number): [number, number] {
    const [w, h] = this.size;
    return [w / 2 + (this.xy[2 * i] - this.camera.x) * this.camera.k, h / 2 - (this.xy[2 * i + 1] - this.camera.y) * this.camera.k];
  }

  screenRadius(i: number): number {
    return this.radius[i] * this.camera.k;
  }

  viewBox(): [number, number, number, number] {
    const [w, h] = this.size;
    const [x0, y1] = this.toWorld(0, 0);
    const [x1, y0] = this.toWorld(w, h);
    return [x0, y0, x1, y1];
  }

  private cellOf(x: number, y: number): number {
    const [minX, minY, w, h] = this.bounds;
    const col = Math.min(GRID - 1, Math.max(0, Math.floor(((x - minX) / w) * GRID)));
    const row = Math.min(GRID - 1, Math.max(0, Math.floor(((y - minY) / h) * GRID)));
    return row * GRID + col;
  }

  /** The person under a screen position, or -1. `visible` can rule people out (hidden bots). */
  pick(px: number, py: number, visible?: (i: number) => boolean): number {
    if (!this.count) return -1;
    const [wx, wy] = this.toWorld(px, py);
    const slack = 5 / this.camera.k;
    const reach = this.maxRadius + slack;
    const [minX, minY, w, h] = this.bounds;
    const c0 = Math.max(0, Math.floor(((wx - reach - minX) / w) * GRID));
    const c1 = Math.min(GRID - 1, Math.floor(((wx + reach - minX) / w) * GRID));
    const r0 = Math.max(0, Math.floor(((wy - reach - minY) / h) * GRID));
    const r1 = Math.min(GRID - 1, Math.floor(((wy + reach - minY) / h) * GRID));
    if ((c1 - c0 + 1) * (r1 - r0 + 1) > 4096) return -1; // zoomed far out: nothing sensible to point at
    let best = -1, bestScore = Infinity;
    for (let row = r0; row <= r1; row++) {
      for (let col = c0; col <= c1; col++) {
        const c = row * GRID + col;
        for (let s = this.cellStart[c]; s < this.cellStart[c + 1]; s++) {
          const i = this.cellItems[s];
          const dx = this.xy[2 * i] - wx, dy = this.xy[2 * i + 1] - wy;
          const d = Math.sqrt(dx * dx + dy * dy);
          if (d > this.radius[i] + slack) continue;
          if (visible && !visible(i)) continue;
          const score = d / (this.radius[i] + slack);
          if (score < bestScore) {
            bestScore = score;
            best = i;
          }
        }
      }
    }
    return best;
  }

  // ---- drawing ----------------------------------------------------------
  draw() {
    if (this.frame) return;
    this.frame = requestAnimationFrame(() => {
      this.frame = 0;
      this.paint();
    });
  }

  private paint() {
    const gl = this.gl, canvas = this.canvas;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(canvas.clientWidth * dpr)), h = Math.max(1, Math.round(canvas.clientHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    gl.viewport(0, 0, w, h);
    gl.clearColor(...(this.glow ? [0.012, 0.014, 0.03] : [0.035, 0.043, 0.063]) as [number, number, number], 1);
    gl.clear(gl.COLOR_BUFFER_BIT);
    const k = this.camera.k * dpr;
    const scale: [number, number] = [(2 * k) / w, (2 * k) / h];
    const now = performance.now();
    const seconds = now / 1000;
    const elapsed = Math.min(now - (this.lastPaint || now), 100);
    this.lastPaint = now;
    let t = 1;
    if (this.morphMs > 0) {
      t = Math.min(1, (now - this.morphStart) / this.morphMs);
      if (t >= 1) {
        this.morphMs = 0;
        this.from = this.xy;
        setTimeout(() => this.onArrive.forEach((f) => f()), 0);
      }
    }
    const travelling = t < 1;
    const focused = !!this.bright && !travelling;
    // Everybody else fades down (and back up) instead of switching at once.
    const target = focused ? this.dimTo : 1;
    this.dim += (target - this.dim) * Math.min(1, elapsed / 140);
    if (Math.abs(target - this.dim) < 0.004) this.dim = target;
    let busy = travelling || this.dim !== target;

    const drawLines = (layer: LineLayer) => {
      const set = this.lines[layer];
      if (!set) return;
      gl.useProgram(this.lineProgram);
      const u = (name: string) => gl.getUniformLocation(this.lineProgram, name);
      gl.uniform2f(u("u_centre"), this.camera.x, this.camera.y);
      gl.uniform2f(u("u_scale"), scale[0], scale[1]);
      gl.uniform2f(u("u_pixel"), 2 / w, 2 / h);
      gl.uniform1f(u("u_width"), (set.width + 1) * dpr);
      gl.uniform4fv(u("u_color"), set.color);
      gl.uniform1f(u("u_flow"), set.flow ? dpr : 0);
      gl.uniform1f(u("u_time"), seconds % 1000);
      if (set.flow) busy = true;
      gl.bindVertexArray(set.vao);
      gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, set.count);
    };
    const drawPoints = (set: PointSet | null, dim: number, min: number, grow: number, ring: number, progress: number) => {
      if (!set || !set.count) return;
      gl.useProgram(this.pointProgram);
      const u = (name: string) => gl.getUniformLocation(this.pointProgram, name);
      gl.uniform2f(u("u_centre"), this.camera.x, this.camera.y);
      gl.uniform2f(u("u_scale"), scale[0], scale[1]);
      gl.uniform1f(u("u_px"), k);
      gl.uniform1f(u("u_min"), min * dpr);
      gl.uniform1f(u("u_max"), this.maxPoint);
      gl.uniform1f(u("u_dim"), dim);
      gl.uniform1f(u("u_grow"), grow);
      gl.uniform1f(u("u_ring"), ring);
      gl.uniform1f(u("u_t"), progress);
      const sky = this.glow && set === this.base;
      gl.uniform1f(u("u_glow"), sky ? 1 : 0);
      gl.uniform1f(u("u_twinkle"), seconds % 1000);
      if (sky) gl.blendFunc(gl.SRC_ALPHA, gl.ONE);
      gl.bindVertexArray(set.vao);
      gl.drawArrays(gl.POINTS, 0, set.count);
      if (sky) gl.blendFuncSeparate(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    };

    if (this.glow) {
      busy = true;
      gl.useProgram(this.starProgram);
      const u = (name: string) => gl.getUniformLocation(this.starProgram, name);
      gl.uniform2f(u("u_shift"), (-this.camera.x * k * 0.06) / w, (this.camera.y * k * 0.06) / h);
      gl.uniform1f(u("u_dpr"), dpr);
      gl.uniform1f(u("u_twinkle"), seconds % 1000);
      gl.bindVertexArray(this.stars);
      gl.drawArrays(gl.POINTS, 0, 1400);
    }
    if (!focused && !travelling) drawLines("view");
    drawPoints(this.base, this.dim, 1.3, 1, 0, t);
    if (!travelling) {
      drawLines("focus");
      drawLines("route");
      drawPoints(this.bright, 1, 4.5, 1.15, 1, 1);
      if (this.pulse) {
        busy = true;
        gl.useProgram(this.pulseProgram);
        const u = (name: string) => gl.getUniformLocation(this.pulseProgram, name);
        gl.uniform2f(u("u_centre"), this.camera.x, this.camera.y);
        gl.uniform2f(u("u_scale"), scale[0], scale[1]);
        gl.uniform1f(u("u_px"), k);
        gl.uniform1f(u("u_dpr"), dpr);
        gl.uniform1f(u("u_max"), this.maxPoint);
        gl.uniform3f(u("u_color"), 0.36, 0.93, 0.6);
        gl.bindVertexArray(this.pulse.vao);
        for (const offset of [0, 0.5]) {
          gl.uniform1f(u("u_phase"), (seconds / 1.8 + offset) % 1);
          gl.drawArrays(gl.POINTS, 0, this.pulse.count);
        }
      }
    }
    if (busy) this.draw(); // keep the animation running
    gl.bindVertexArray(null);
  }
}
