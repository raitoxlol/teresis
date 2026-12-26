// Paints the Teresis meadow: bushes, grass and lotus flowers, on a transparent sky.
// Seeded, so the same code always paints the same picture. Run through paint.mjs.
(() => {
let seed = 1;
const rnd = () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646;
const range = (a, b) => a + (b - a) * rnd();
const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));

// value noise for light patches
const hash = (x, y) => { const s = Math.sin(x * 127.1 + y * 311.7) * 43758.5453; return s - Math.floor(s); };
const noise = (x, y) => {
  const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
  const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
  return (hash(xi, yi) * (1 - u) + hash(xi + 1, yi) * u) * (1 - v) + (hash(xi, yi + 1) * (1 - u) + hash(xi + 1, yi + 1) * u) * v;
};
const fbm = (x, y) => noise(x, y) * .55 + noise(x * 2.1, y * 2.1) * .3 + noise(x * 4.3, y * 4.3) * .15;

const hex = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const ramp = (stops, t) => {
  t = clamp(t) * (stops.length - 1);
  const i = Math.min(stops.length - 2, Math.floor(t)), f = t - i;
  return stops[i].map((v, k) => v + (stops[i + 1][k] - v) * f);
};
const mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);
const css = (c, a = 1) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;

const LEAF = ['#0b2a1d', '#123a2a', '#1e5236', '#35723f', '#5f9442', '#97b84a', '#d3d866'].map(hex);
const BLADE = ['#0f3324', '#1d5033', '#357240', '#5b9441', '#89b545', '#bfd152', '#eae47a'].map(hex);
const HAZE = hex('#cfe0d3');

function leafDab(g, x, y, r, angle, colour, alpha) {
  g.fillStyle = css(colour, alpha);
  g.beginPath();
  g.ellipse(x, y, r, r * .52, angle, 0, 6.2832);
  g.fill();
}

// A bush is a heap of leaf clumps, each lit from the upper left like a sphere.
function bush(g, cx, base, w, h, haze = 0, leaf = 7) {
  const clumps = [];
  const n = Math.round(10 + w / 28);
  for (let i = 0; i < n; i++) {
    const u = rnd() * 2 - 1;
    const x = cx + u * w * .5;
    const top = h * (1 - u * u * .62);
    const r = range(.2, .34) * Math.min(w, h * 1.6) * (1 - Math.abs(u) * .25);
    const y = base - range(.05, 1) * Math.max(0, top - r);
    clumps.push({x, y, r});
  }
  clumps.sort((a, b) => a.y - b.y);
  // solid core so the sky never shows through the middle
  g.fillStyle = css(mix(LEAF[1], HAZE, haze));
  for (const c of clumps) {
    g.beginPath(); g.arc(c.x, c.y, c.r * .72, 0, 6.2832); g.fill();
    g.beginPath(); g.ellipse(c.x, (c.y + base) / 2, c.r * .66, Math.max(1, (base - c.y) / 2), 0, 0, 6.2832); g.fill();
  }
  for (const c of clumps) {
    const dabs = Math.round(c.r * c.r / (leaf * leaf) * 7.5);
    for (let i = 0; i < dabs; i++) {
      const a = rnd() * 6.2832, d = Math.sqrt(rnd()) * 1.06;
      const nx = Math.cos(a) * d, ny = Math.sin(a) * d;
      const nz = Math.sqrt(Math.max(0, 1 - d * d));
      const lit = clamp((-nx * .5 - ny * .72 + nz * .48) * .78 + .06);
      const low = clamp((c.y + ny * c.r - (base - h * .45)) / (h * .55));
      const t = lit * (1 - low * .55) + (fbm((c.x + nx * c.r) / 38, (c.y + ny * c.r) / 38) - .5) * .55 + (rnd() - .5) * .16;
      const colour = mix(ramp(LEAF, t), HAZE, haze);
      leafDab(g, c.x + nx * c.r, c.y + ny * c.r, leaf * range(.6, 1.25), range(-.9, .9) + nx * .8, colour, d > .96 ? .85 : 1);
    }
  }
}

function blade(g, x, y, len, lean, width, root, tip) {
  const tx = x + lean, ty = y - len;
  const grad = g.createLinearGradient(x, y, tx, ty);
  grad.addColorStop(0, css(root)); grad.addColorStop(1, css(tip));
  g.fillStyle = grad;
  g.beginPath();
  g.moveTo(x - width / 2, y);
  g.quadraticCurveTo(x - width / 4 + lean * .18, y - len * .62, tx, ty);
  g.quadraticCurveTo(x + width / 2 + lean * .22, y - len * .55, x + width / 2, y);
  g.fill();
}

// The Teresis lotus, used as the meadow's flower.
const LOTUS = new Path2D(window.LOTUS_D);
function lotus(g, x, y, size, colour) {
  g.save();
  g.translate(x - size / 2, y - size * .82);
  g.scale(size / 156, size / 156);
  g.fillStyle = colour;
  g.fill(LOTUS);
  g.restore();
}
function daisy(g, x, y, r, petals = 6, petal = '#fff8e6', heart = '#e2a93f') {
  g.fillStyle = petal;
  for (let i = 0; i < petals; i++) {
    const a = i / petals * 6.2832 + .3;
    g.beginPath(); g.ellipse(x + Math.cos(a) * r * .62, y + Math.sin(a) * r * .4, r * .52, r * .26 * Math.sqrt(6 / petals), a, 0, 6.2832); g.fill();
  }
  g.fillStyle = heart;
  g.beginPath(); g.arc(x, y, r * .3, 0, 6.2832); g.fill();
}

function paint(canvas, W, H, opts) {
  seed = opts.seed ?? 11;
  canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d');
  const u = H / 560;                         // painting unit
  const flowers = [];                        // remembered for the halation map

  // crest lines, as fractions of the height
  const hill = (x, base, amp, f, p) => H * (base + amp * Math.sin(x / W * f + p) + amp * .35 * Math.sin(x / W * f * 2.7 + p * 2));

  const groundFill = (crest, top, bottom) => {
    const grad = g.createLinearGradient(0, crest(W / 2) - 40 * u, 0, H);
    grad.addColorStop(0, css(top)); grad.addColorStop(1, css(bottom));
    g.fillStyle = grad;
    g.beginPath(); g.moveTo(0, H);
    for (let x = 0; x <= W + 8; x += 8) g.lineTo(x, crest(x));
    g.lineTo(W, H); g.fill();
  };

  const meadow = (crest, depthPx, count, len, width, lightBias, haze, flowerRate, flowerSize) => {
    const items = [];
    for (let i = 0; i < count; i++) {
      const x = rnd() * (W + 40) - 20;
      const d = Math.pow(rnd(), 1.15) * depthPx;
      items.push({x, y: crest(x) + d * 1.04 + len * .12, d});
    }
    items.sort((a, b) => a.y - b.y);
    for (const it of items) {
      const sun = fbm(it.x / (190 * u) + opts.seed, it.y / (74 * u));
      const near = it.d / depthPx;
      const t = clamp(lightBias + (sun - .5) * 1.55 - near * .3 + (rnd() - .5) * .16);
      const tip = mix(ramp(BLADE, t + .17), HAZE, haze), root = mix(ramp(BLADE, t - .2), HAZE, haze);
      const wind = (fbm(it.x / (120 * u), it.y / (90 * u)) - .42) * len * 1.2;
      blade(g, it.x, it.y, len * range(.55, 1.35), wind + range(-.28, .28) * len, width * range(.7, 1.3), root, tip);
      if (rnd() < flowerRate * clamp((fbm(it.x / (110 * u), it.y / (60 * u)) - .45) * 5)) {
        const s = flowerSize * range(.65, 1.2);
        flowers.push({x: it.x, y: it.y - len * .8, s, gold: rnd() < .42, haze});
        const f = flowers[flowers.length - 1];
        if (f.gold) lotus(g, f.x, f.y, s * 2.5, css(mix(hex('#f0bc4e'), HAZE, haze)));
        else daisy(g, f.x, f.y, s);
      }
    }
  };

  const skyline = opts.skyline;
  const skirt = (cx, base, w) => {            // grass round a bush's foot
    const items = [];
    for (let i = 0; i < w * .75; i++) items.push({x: cx + (rnd() - .5) * w * 1.15, y: base + (rnd() - .35) * 15 * u});
    items.sort((a, b) => a.y - b.y);
    for (const it of items) {
      const t = clamp(.46 + (fbm(it.x / (60 * u), it.y / (40 * u)) - .5) * 1.1);
      blade(g, it.x, it.y, range(8, 19) * u, range(-5, 7) * u, 2.8 * u, ramp(BLADE, t - .18), ramp(BLADE, t + .14));
    }
  };

  // 1. far ridge, pale in the haze
  const far = (x) => hill(x, skyline.far, .035, 7.5, 1.1);
  groundFill(far, mix(hex('#6aa468'), HAZE, .2), mix(hex('#8db04c'), HAZE, .06));
  meadow(far, H * .16, Math.round(W * 4.2), 8 * u, 2.2 * u, .7, .2, .006, 2.2 * u);
  for (let i = 0; i < W / (46 * u); i++) {
    const x = rnd() * W;
    bush(g, x, far(x) + 12 * u, range(34, 84) * u, range(20, 46) * u, .34, 3 * u);
  }

  // The headline stands here: what is painted from now on is also its mask.
  const back = document.createElement('canvas');
  back.width = W; back.height = H;
  back.getContext('2d').drawImage(canvas, 0, 0);
  g.clearRect(0, 0, W, H);

  // 2. middle hill
  const mid = (x) => hill(x, skyline.mid, .045, 5.2, 4.1);
  groundFill(mid, hex('#7ea94c'), hex('#2f6a3b'));
  meadow(mid, H * .2, Math.round(W * 7), 11 * u, 2.4 * u, .62, .14, .014, 3.4 * u);

  // 3. bushes framing the headline, left and right
  for (const b of opts.bushesBack) { bush(g, b[0] * W, b[1] * H, b[2] * u, b[3] * u, .2, 5.4 * u); skirt(b[0] * W, b[1] * H, b[2] * u); }
  const shapes = document.createElement('canvas');
  shapes.width = W; shapes.height = H;
  const sg = shapes.getContext('2d');
  for (const b of opts.bushes) {
    const keep = seed;
    bush(g, b[0] * W, b[1] * H, b[2] * u, b[3] * u, 0, 7 * u);
    const after = seed; seed = keep;
    bush(sg, b[0] * W, b[1] * H, b[2] * u, b[3] * u, 0, 7 * u);
    seed = after;
  }
  // what grows in front of the bushes is grass again
  sg.globalCompositeOperation = 'destination-out';
  sg.beginPath(); sg.moveTo(0, H);
  for (let x = 0; x <= W + 8; x += 8) sg.lineTo(x, hill(x, skyline.near, .04, 4.3, .6) + (hash(x, 3) - .5) * 26 * u);
  sg.lineTo(W, H); sg.fill();

  // 4. near meadow
  const near = (x) => hill(x, skyline.near, .04, 4.3, .6);
  groundFill(near, hex('#4f8a3f'), hex('#0f3626'));
  meadow(near, H - skyline.near * H + 30 * u, Math.round(W * (H - skyline.near * H) / (70 * u * u) * u), 25 * u, 4.2 * u, .58, 0, .03, 6.6 * u);

  // 5. foreground tufts
  const front = (x) => H * .93 + Math.sin(x / W * 9) * 14 * u;
  meadow(front, H * .1, Math.round(W * .9), 52 * u, 6 * u, .4, 0, .07, 10.5 * u);

  const cut = document.createElement('canvas');
  cut.width = W; cut.height = H;
  cut.getContext('2d').drawImage(canvas, 0, 0);
  g.globalCompositeOperation = 'destination-over';
  g.drawImage(back, 0, 0);
  g.globalCompositeOperation = 'source-over';
  return {flowers, shapes, front: cut};
}

// Data map for the shader, a quarter of the size.
// R: halation (highlights spread wide, as film does). G: where the bushes are. B: where flowers are.
function maps(source, flowers, shapes, W, H) {
  const w = Math.round(W / 4), h = Math.round(H / 4);
  const make = () => { const c = document.createElement('canvas'); c.width = w; c.height = h; return [c, c.getContext('2d', {willReadFrequently: true})]; };

  const [bright, b] = make();
  b.drawImage(source, 0, 0, w, h);
  const im = b.getImageData(0, 0, w, h), d = im.data;
  for (let i = 0; i < d.length; i += 4) {
    const lum = (d[i] * .35 + d[i + 1] * .55 + d[i + 2] * .1) / 255;
    const k = clamp((lum - .6) * 3) * (d[i + 3] / 255) * 255;
    d[i] = d[i + 1] = d[i + 2] = k; d[i + 3] = 255;
  }
  b.putImageData(im, 0, 0);
  for (const f of flowers) {
    const r = f.s * .75;
    const grad = b.createRadialGradient(f.x / 4, f.y / 4, 0, f.x / 4, f.y / 4, r);
    grad.addColorStop(0, `rgba(255,255,255,${.95 - f.haze})`); grad.addColorStop(1, 'rgba(255,255,255,0)');
    b.fillStyle = grad; b.fillRect(f.x / 4 - r, f.y / 4 - r, r * 2, r * 2);
  }
  const [halo, g] = make();
  g.fillStyle = '#000'; g.fillRect(0, 0, w, h);
  g.globalCompositeOperation = 'lighter';
  for (const [blur, alpha] of [[1.5, .6], [6, .75], [16, .55]]) { g.filter = `blur(${blur}px)`; g.globalAlpha = alpha; g.drawImage(bright, 0, 0); }

  const [leaf, l] = make();
  l.drawImage(shapes, 0, 0, w, h);

  const [bloom, f2] = make();
  f2.fillStyle = '#fff';
  for (const f of flowers) { if (f.glow) continue; f2.beginPath(); f2.arc(f.x / 4, f.y / 4, Math.max(1.3, f.s / 4 * .8), 0, 6.2832); f2.fill(); }

  const [out, o] = make();
  const r = g.getImageData(0, 0, w, h).data, gl = l.getImageData(0, 0, w, h).data, bl = f2.getImageData(0, 0, w, h).data;
  const res = o.createImageData(w, h), t = res.data;
  for (let i = 0; i < t.length; i += 4) { t[i] = r[i]; t[i + 1] = gl[i + 3]; t[i + 2] = bl[i + 3]; t[i + 3] = 255; }
  o.putImageData(res, 0, 0);
  return out;
}

// The near half of a painting as a flat cut-out, half the size. The page holds the headline behind it.
function mask(front) {
  const c = document.createElement('canvas');
  c.width = front.width / 2; c.height = front.height / 2;
  const g = c.getContext('2d');
  g.drawImage(front, 0, 0, c.width, c.height);
  g.globalCompositeOperation = 'source-in';
  g.fillRect(0, 0, c.width, c.height);
  return c;
}

// The pieces, for other art made from the same meadow (backdrops.js).
const kit = {BLADE, LEAF, bush, blade, lotus, daisy, fbm, hash, hex, mix, ramp, css, clamp, rnd: () => rnd(), range, setSeed: (s) => { seed = s; }};
window.teresisPaint = {paint, maps, mask, kit};
})();
