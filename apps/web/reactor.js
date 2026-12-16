// The light at the centre of the voice view: an arc reactor with an atom for a core,
// drawn by one shader on one square. The reactor is solid, so it shows its sides as it
// leans. Its outer edge is a recording: each bar is how loud it was, newest at the top,
// running clockwise into the past.

const BARS = 120;
const WIDE = 1.26; // how far out the picture goes, the reactor's own edge being at 0.75
const STEP_MS = 80; // one bar, so the rim holds about ten seconds

// Off and asleep are the same unlit machine, with an ember left in the sleeping one.
// What each state looks like: the light of the reactor, the colour it is paired with,
// how fast it turns, how bright it burns, and how much of it is the sweep that says work
// is going on.
const WORK = { color: [1.0, 0.62, 0.26], pair: [1.0, 0.42, 0.2], spin: 0.4, glow: 1.2, busy: 1 };
const LOOKS = {
  off: { color: [0.36, 0.41, 0.49], pair: [0.3, 0.32, 0.4], spin: 0.0, glow: 0.12, busy: 0 },
  asleep: { color: [0.26, 0.42, 0.66], pair: [0.3, 0.32, 0.5], spin: 0.0, glow: 0.2, busy: 0 },
  listening: { color: [0.14, 0.52, 1.0], pair: [0.36, 0.46, 1.0], spin: 0.16, glow: 1.3, busy: 0 },
  hearing: WORK,
  thinking: WORK,
  speaking: { color: [0.16, 0.74, 0.96], pair: [0.5, 0.9, 1.0], spin: 0.24, glow: 1.35, busy: 0 },
};

const VERTEX = "attribute vec2 a; varying vec2 p; void main() { p = a; gl_Position = vec4(a, 0.0, 1.0); }";

const FRAGMENT = `
precision highp float;
varying vec2 p;
uniform vec3 color, pair, clock;
uniform vec2 lean;
uniform float battery;
uniform float turn, sweep, level, glow, busy, open, px, shift;
uniform sampler2D bars;
const vec3 GOLD = vec3(1.0, 0.66, 0.26);
const float TAU = 6.2831853, BARS = ${BARS}.0, EYE = 3.4, COILS = 10.0, WIDE = ${WIDE};
const int LAYERS = 10, NUCLEONS = 14, ORBITS = 4;

float hash(vec2 v) { return fract(sin(dot(v, vec2(127.1, 311.7))) * 43758.5453); }
float inside(float d) { return smoothstep(px, -px, d); }
float noise(vec2 v) {
  vec2 i = floor(v), f = fract(v);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
}
float line(float d, float w) { return smoothstep(w + px, w - px, abs(d)); }
float bloom(float d, float w) { return exp(-d * d / (w * w)); }
float around(vec2 q) { return fract(atan(q.x, q.y) / TAU + 1.0); } // 0 at the top, clockwise

mat3 leaning() {
  vec2 c = cos(lean), s = sin(lean);
  return mat3(1, 0, 0, 0, c.x, s.x, 0, -s.x, c.x) * mat3(c.y, 0, -s.y, 0, 1, 0, s.y, 0, c.y);
}

// How far a point of the disc is outside the nearest coil.
float coil(float r, float a) {
  float across = abs(fract(a * COILS) - 0.5) / COILS * TAU * r;
  return max(max(0.475 - r, r - 0.645), across - 0.36 / COILS * TAU * r);
}
float rim(float r, float a) {
  // A machined ring: five clamps stand out over the coils, between fine cuts.
  float clamp5 = abs(fract(a * 5.0 + 0.5) - 0.5) / 5.0 * TAU * r;
  return max(max(0.682 - 0.03 * step(clamp5, 0.05) - r, r - 0.742), 0.0025 - abs(clamp5 - 0.062));
}

void main() {
  vec2 s = p * WIDE;
  mat3 m = leaning();
  // The eye and its ray, turned into the reactor's own space instead of turning the reactor.
  vec3 eye = vec3(0.0, 0.0, EYE) * m;
  vec3 ray = normalize(vec3(s, -EYE)) * m;
  vec3 rgb = vec3(0.0);
  vec3 hot = mix(color, vec3(1.0), 0.65);
  float power = glow * open;
  float lively = smoothstep(0.3, 1.2, power); // the instruments have no light of their own when it is off

  // The solid parts, cut into layers from the front to the back.
  float clear = 1.0;
  if (length(s) < 0.95) for (int n = 0; n < LAYERS; n++) {
    float depth = float(n) / float(LAYERS - 1);
    vec2 q = eye.xy + ray.xy * ((0.07 - 0.16 * depth - eye.z) / ray.z);
    float r = length(q), a = around(q);
    float near = exp(-(r - 0.44) * 9.0); // the light of the tube, falling off outwards
    float c = inside(coil(r, a)), h = inside(rim(r, a));
    vec3 metal;
    if (n == 0) {
      // Wire wound round the coil, and a band clamped across it.
      float wire = 0.5 + 0.5 * cos(fract(a * COILS) * TAU * 9.0);
      float band = line(r - 0.56, 0.018);
      vec3 wound = mix(vec3(0.07, 0.035, 0.025), vec3(0.62, 0.33, 0.17), wire * wire); // copper
      wound = mix(wound, vec3(0.2, 0.21, 0.25), band) * (0.55 + 0.45 * dot(q / max(r, 0.01), vec2(-0.5, 0.85)));
      wound += color * (near * 0.55 + line(r - 0.485, 0.004) * 0.5) * power;
      vec3 steel = vec3(0.10, 0.11, 0.13) * (0.75 + 0.6 * dot(q / max(r, 0.01), vec2(-0.5, 0.85)));
      steel = mix(steel, GOLD * 0.42 * (0.55 + 0.6 * dot(q / max(r, 0.01), vec2(-0.5, 0.85))), line(r - 0.734, 0.005) + line(r - 0.692, 0.003));
      steel += GOLD * (line(r - 0.734, 0.005) + line(r - 0.692, 0.003)) * 0.5 * lively;
      steel += color * (line(r - 0.683, 0.0022) * 0.7 + line(r - 0.747, 0.0016) * 0.35) * power;
      // A lamp in each clamp.
      float lamp = abs(fract(a * 5.0 + 0.5) - 0.5) / 5.0 * TAU * r;
      steel += pair * (bloom(length(vec2(lamp, r - 0.712)), 0.012) * 1.6 + bloom(length(vec2(lamp, r - 0.712)), 0.035) * 0.35) * power;
      metal = mix(steel, wound, c);
    } else {
      // The sides catch the light that comes out between the coils.
      metal = mix(vec3(0.035), color * 0.22 * power, c) * (1.0 - 0.6 * depth) + color * near * 0.28 * power * c;
    }
    float solid = max(c, h);
    rgb += metal * solid * clear;
    clear *= 1.0 - solid;
  }

  // Behind them: light, brightest at the tube and leaking out between the coils.
  vec2 q = eye.xy + ray.xy * ((-0.09 - eye.z) / ray.z);
  float r = length(q), a = around(q);
  float chase = fract(a - sweep);
  float work = mix(1.0, 0.4 + 1.7 * pow(chase, 4.0) * smoothstep(1.0, 0.93, chase), busy);
  float lit = smoothstep(a - 0.03, a + 0.03, open * 1.06 - 0.03) * mix(smoothstep(0.0, 0.06, a), 1.0, open);
  float back = exp(-abs(r - 0.46) * (r < 0.46 ? 18.0 : 6.0)) * (0.5 + 0.4 * level) + line(r - 0.66, 0.005) * 0.6;
  // The floor of the chamber: fine rings and spokes, just visible.
  back += (line(r - 0.2, 0.0012) + line(r - 0.3, 0.0012) + smoothstep(0.0022, 0.0, abs(fract(a * 20.0) - 0.5) / 20.0 * TAU * r) * step(0.2, r)) * step(r, 0.4) * 0.16;
  rgb += mix(color, pair, smoothstep(0.5, 0.72, r) * 0.6) * back * work * lit * power * clear * step(r, 0.755);

  // The tube itself, in front.
  q = eye.xy + ray.xy * ((0.05 - eye.z) / ray.z);
  r = length(q); a = around(q);
  chase = fract(a - sweep);
  work = mix(1.0, 0.35 + 1.7 * pow(chase, 4.0) * smoothstep(1.0, 0.93, chase), busy);
  lit = smoothstep(a - 0.03, a + 0.03, open * 1.06 - 0.03) * mix(smoothstep(0.0, 0.06, a), 1.0, open);
  float d = r - 0.442;
  rgb += (hot * line(d, 0.0075) + color * (bloom(d, 0.02 + 0.012 * level) * 0.8 + bloom(d, 0.075 + 0.05 * level) * 0.2)) * work * lit * power;
  rgb += color * line(r - 0.405, 0.0016) * 0.35 * step(fract(a * 3.0 + turn * 0.4), 0.8) * lit * power;

  // The recording, on the same plane.
  float slot = a * BARS, i = floor(slot);
  float loud = texture2D(bars, vec2((i + 0.5) / BARS, 0.5)).r;
  float across = abs(fract(slot) - 0.5) / BARS * TAU * r;
  float from = 0.79, to = from + 0.008 + 0.15 * loud;
  float bar = smoothstep(0.006 + px, 0.006 - px, across) * smoothstep(from - px, from + px, r) * smoothstep(to + px, to - px, r);
  if (i < 0.5) bar *= shift; // the newest grows in while the one before it settles
  rgb += mix(color, pair, clamp((r - from) / 0.13, 0.0, 1.0)) * bar * mix(1.1, 0.22, i / BARS) * (0.45 + 0.9 * loud) * lit * power;

  // Around it, instruments. The innermost is the time: sixty seconds filling up, then the
  // minutes and the hours as arcs.
  float second = floor(a * 60.0 + 0.5);
  float tick = abs(a * 60.0 - second) / 60.0 * TAU * r;
  float five = step(abs(fract(second / 5.0 + 0.5) - 0.5), 0.01);
  float passed = smoothstep(clock.x + 0.004, clock.x, a);
  float newest = exp(-fract(clock.x - a + 1.0) * 14.0);
  float dial = smoothstep(0.0028 + px, 0.0028 - px, tick) * inside(abs(r - 0.992) - mix(0.010, 0.018, five));
  vec3 dials = mix(vec3(0.32, 0.36, 0.44), mix(color, pair, a), passed) * dial * (0.35 + 0.35 * passed + 1.3 * newest);
  dials += pair * (line(r - 1.034, 0.0035) * step(a, clock.y) * 0.9 + line(r - 1.034, 0.001) * 0.22);
  dials += color * (line(r - 1.056, 0.0035) * step(a, clock.z) * 0.9 + line(r - 1.056, 0.001) * 0.22);
  // Left, the battery. Right, how loud it is.
  float left = (a - 0.60) / 0.30, right = (0.40 - a) / 0.30;
  float cut = step(0.18, fract(a * 100.0));
  vec3 charge = battery < 0.2 ? vec3(1.0, 0.28, 0.25) : mix(color, vec3(1.0), 0.45);
  float gauge = inside(abs(r - 1.112) - 0.014) * cut;
  dials += step(0.0, left) * step(left, 1.0) * gauge * step(0.0, battery) * mix(vec3(0.09, 0.11, 0.14), charge * 0.42, step(left, battery));
  dials += step(0.0, right) * step(right, 1.0) * gauge * mix(vec3(0.09, 0.11, 0.14), mix(color, vec3(1.0), 0.2) * 0.7, step(right, level));
  // Two broken rings turning against each other outside everything.
  float b = fract(a + turn * 0.05), c = fract(a - turn * 0.08);
  dials += color * line(r - 1.158, 0.0018) * step(fract(b * 4.0), 0.72) * 0.45;
  dials += pair * line(r - 1.178, 0.0045) * step(fract(c * 3.0), 0.12) * 0.8;
  // A slow radar, the haze it lights, and sparks drifting outwards in it.
  float ringed = smoothstep(0.76, 0.84, r) * smoothstep(1.22, 1.02, r);
  float beam = fract(a - turn * 0.35);
  beam = pow(beam, 7.0) * smoothstep(1.0, 0.94, beam);
  vec2 u = q / max(r, 0.01);
  float haze = noise(u * 2.2 + turn * 0.15) * noise(u * 4.7 - turn * 0.2 + r * 5.0);
  dials += mix(color, pair, noise(u * 1.4 + 9.0)) * ringed * (haze * 0.15 + beam * 0.1 + 0.012) * (0.6 + 0.8 * level);
  vec2 cell = vec2(a * 80.0, r * 22.0 - turn * 0.9), id = vec2(mod(floor(cell.x), 80.0), floor(cell.y));
  vec2 inner = fract(cell) - 0.2 - 0.6 * vec2(hash(id), hash(id + 7.0));
  float spark = bloom(length(inner * vec2(TAU * r / 80.0, 1.0 / 22.0)), 0.0032 + 0.003 * hash(id + 3.0)) * step(0.88, hash(id + 11.0));
  dials += mix(mix(color, pair, step(0.5, hash(id + 5.0))), vec3(1.0), 0.3) * spark * ringed * (0.45 + 0.7 * beam + 0.5 * level);
  // Gold, and colour that changes round the ring like an oil film.
  float film = 0.5 + 0.5 * sin(a * TAU * 2.0 + turn * 0.8);
  dials += GOLD * line(r - 1.012, 0.0014) * 0.5;
  dials += mix(mix(color, pair, film), GOLD, pow(1.0 - film, 3.0) * 0.8) * (line(r - 1.2, 0.003) * 0.5 + bloom(r - 1.2, 0.014) * 0.1);
  // Light thrown out through the gaps between the coils.
  float shaft = pow(0.5 + 0.5 * cos(a * COILS * TAU), 5.0) * (0.75 + 0.25 * sin(a * TAU * 3.0 + turn));
  dials += mix(color, pair, smoothstep(0.75, 1.2, r)) * shaft * smoothstep(0.75, 0.79, r) * exp(-(r - 0.76) * 5.5) * (0.12 + 0.3 * level);
  dials += color * smoothstep(0.75, 0.78, r) * exp(-(r - 0.75) * 6.0) * 0.22;
  rgb += dials * lit * power * lively;

  // The atom. Seen straight on from its own centre, which leans with the rest.
  vec2 o = s - (m * vec3(0.0, 0.0, 0.05)).xy;
  float core = 0.0, top = -1.0, kind = 0.0;
  vec3 face = vec3(0.0);
  float swell = 1.0 + 0.16 * level;
  float far = length(o);
  if (far < 0.17) for (int n = 0; n < NUCLEONS; n++) {
    float f = float(n);
    float y = 1.0 - (f + 0.5) * 2.0 / float(NUCLEONS), w = sqrt(1.0 - y * y), g = f * 2.39996 + turn * 1.3;
    vec3 at = vec3(w * cos(g), y, w * sin(g));
    at.yz = vec2(at.y * 0.9 - at.z * 0.44, at.y * 0.44 + at.z * 0.9);
    at *= 0.078 * swell;
    vec2 off = (o - at.xy) / 0.045;
    float l = dot(off, off);
    if (l < 1.0) {
      float z = sqrt(1.0 - l);
      if (at.z + z * 0.045 > top) {
        top = at.z + z * 0.045; face = vec3(off, z); kind = mod(f, 2.0);
        core = smoothstep(1.0, 1.0 - 45.0 * px, l);
      }
    }
  }
  rgb += color * (bloom(far, 0.17 + 0.08 * level) * (0.55 + 0.5 * level) + bloom(far, 0.33) * 0.1) * power;
  float shade = max(dot(face, normalize(vec3(-0.45, 0.6, 0.75))), 0.0);
  // Lit from a lamp and from within: the edges burn, so it is energy and not plastic.
  float edge = pow(1.0 - face.z, 1.6);
  vec3 ball = mix(color * 0.42, mix(color, vec3(1.0), 0.35) * 0.85, kind) * (0.2 + 0.8 * shade) + color * edge * 1.1 + vec3(1.0) * pow(shade, 26.0) * 0.45;
  rgb = mix(rgb, ball * (0.25 + 0.75 * power) * open, core);

  if (far < 0.42) for (int n = 0; n < ORBITS; n++) {
    float f = float(n);
    // Each orbit is a circle stood nearly on edge, and they precess together.
    float tilt = 1.17 + 0.09 * sin(f * 2.1), phi = f * TAU / 2.0 / float(ORBITS) + turn * 0.22;
    vec3 u = vec3(-sin(phi), cos(phi), 0.0);
    vec3 k = vec3(sin(tilt) * cos(phi), sin(tilt) * sin(phi), cos(tilt));
    vec3 v = cross(k, u);
    float z = -dot(k.xy, o) / k.z, size = 0.335 + 0.012 * f;
    vec3 on = vec3(o, z);
    float reach = length(on);
    float slope = max(length((o - z * k.xy / k.z) / max(reach, 0.001)), 0.35);
    float gap = (reach - size) / slope;
    float front = 0.5 + 0.5 * z / size;
    float hidden = z < 0.0 ? 1.0 - core : 1.0;
    // Two electrons to an orbit, each dragging light behind it.
    float way = fract(atan(dot(on, v), dot(on, u)) / TAU - (turn * (1.5 + 0.17 * f) + f * 0.31) * (mod(f, 2.0) < 0.5 ? 1.0 : -1.0));
    if (mod(f, 2.0) > 0.5) way = 1.0 - way;
    float trail = pow(fract(way * 2.0), 5.0);
    float path = line(gap, 0.0014) * (0.16 + 0.3 * front) + (line(gap, 0.0026) + bloom(gap, 0.012) * 0.4) * trail * (0.35 + 0.65 * front);
    vec3 hue = mix(mix(color, pair, mod(f, 2.0)), vec3(1.0), 0.15);
    rgb += hue * path * 1.15 * hidden * power;
    for (int e = 0; e < 2; e++) {
      float along = ((turn * (1.5 + 0.17 * f) + f * 0.31) * (mod(f, 2.0) < 0.5 ? 1.0 : -1.0) + float(e) * 0.5) * TAU;
      vec3 at = (u * cos(along) + v * sin(along)) * size;
      float near = 0.5 + 0.5 * at.z / size, w = length(o - at.xy), big = 0.009 + 0.008 * near;
      float seen = at.z < 0.0 ? 1.0 - core : 1.0;
      rgb += (vec3(1.0) * inside(w - big) + hue * bloom(w, big * 2.8)) * (0.35 + 0.65 * near) * seen * power;
    }
  }

  rgb = 1.0 - exp(-rgb * 1.5);
  rgb += (hash(p * 913.0) - 0.5) / 255.0; // or the glow shows as steps
  rgb = max(rgb * smoothstep(1.0, 0.94, length(p)), 0.0);
  gl_FragColor = vec4(rgb, max(rgb.r, max(rgb.g, rgb.b)));
}`;

/** Start drawing on a canvas. Returns null where the browser has no WebGL. `working` is
 *  told when the graphics card drops the picture (sleep, a driver update) and when it is back. */
export function reactor(canvas, working, most = 1100) {
  const gl = canvas.getContext("webgl", { alpha: true, premultipliedAlpha: true, antialias: false });
  if (!gl) return null;

  function build() {
    const program = gl.createProgram();
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0);
    gl.bindAttribLocation(program, 0, "a");
    gl.vertexAttribPointer(gl.getAttribLocation(program, "a"), 2, gl.FLOAT, false, 0, 0);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST],
      [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
    gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
    return Object.fromEntries(
      ["color", "pair", "clock", "battery", "lean", "turn", "sweep", "level", "glow", "busy", "open", "px", "shift"].map((n) => [n, gl.getUniformLocation(program, n)]),
    );
  }
  let at = build();
  if (!at) return null;

  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const bars = new Uint8Array(BARS);
  const now = { color: [...LOOKS.off.color], pair: [...LOOKS.off.pair], spin: 0, glow: 0, busy: 0, level: 0 };
  let battery; // not every browser says
  navigator.getBattery?.().then((b) => { battery = b; });
  let look = LOOKS.off;
  let heard = 0;
  let turn = 0;
  let sweep = 0;
  let open = 0;
  let last = 0;
  let sinceBar = 0;
  let frame = 0;

  function draw(time) {
    frame = requestAnimationFrame(draw);
    const ms = Math.min(time - last, 100);
    last = time;
    const ease = 1 - Math.exp(-ms / 220);
    for (const k of ["spin", "glow", "busy"]) now[k] += (look[k] - now[k]) * ease;
    for (const k of ["color", "pair"]) look[k].forEach((v, i) => { now[k][i] += (v - now[k][i]) * ease; });
    now.level += (heard - now.level) * (1 - Math.exp(-ms / (heard > now.level ? 45 : 160)));
    sinceBar += ms;
    while (sinceBar >= STEP_MS) {
      sinceBar -= STEP_MS;
      bars.copyWithin(1, 0);
      bars[0] = Math.round(now.level * 255);
    }
    if (still.matches) {
      open = 1;
    } else {
      turn += now.spin * ms / 1000;
      sweep = (sweep + ms / 1600) % 1;
      open = Math.min(1, open + ms / 1100);
    }

    // Past this many pixels a laptop's own graphics would have to work for it.
    const size = Math.round(Math.min(canvas.clientWidth * devicePixelRatio, most));
    if (canvas.width !== size) canvas.width = canvas.height = size;
    gl.viewport(0, 0, size, size);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, BARS, 1, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, bars);
    gl.uniform3fv(at.color, now.color);
    gl.uniform3fv(at.pair, now.pair);
    const date = new Date();
    const seconds = date.getSeconds() + date.getMilliseconds() / 1000;
    const minutes = date.getMinutes() + seconds / 60;
    gl.uniform3f(at.clock, seconds / 60, minutes / 60, ((date.getHours() % 12) + minutes / 60) / 12);
    gl.uniform1f(at.battery, battery?.level ?? -1);
    // It leans back, and sways enough to be seen to be solid.
    const sway = still.matches ? 0 : time / 1000;
    gl.uniform2f(at.lean, -0.34 + 0.12 * Math.sin(sway * 0.5), 0.28 * Math.sin(sway * 0.37));
    gl.uniform1f(at.turn, turn);
    gl.uniform1f(at.sweep, sweep);
    gl.uniform1f(at.level, now.level);
    gl.uniform1f(at.glow, now.glow);
    gl.uniform1f(at.busy, now.busy);
    gl.uniform1f(at.open, 1 - (1 - open) ** 3);
    gl.uniform1f(at.px, (1.5 * WIDE) / size);
    gl.uniform1f(at.shift, sinceBar / STEP_MS);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }

  const start = () => {
    last = performance.now();
    if (!frame) frame = requestAnimationFrame(draw);
  };
  const stop = () => {
    cancelAnimationFrame(frame);
    frame = 0;
  };
  canvas.addEventListener("webglcontextlost", (e) => {
    e.preventDefault(); // or it is never given back
    working(false);
  });
  canvas.addEventListener("webglcontextrestored", () => {
    at = build();
    working(Boolean(at));
    if (!at) stop();
  });

  return {
    set(state, level) {
      const dark = (l) => l === LOOKS.off || l === LOOKS.asleep;
      if (dark(look) && !dark(LOOKS[state])) open = 0; // the light runs round it as it wakes
      look = LOOKS[state];
      heard = level;
    },
    start,
    stop,
  };
}
