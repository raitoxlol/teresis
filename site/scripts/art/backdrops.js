// Soft-focus backdrops that sit behind Teresis interface cards: a sky, the meadow's bushes, grass
// set in text characters, and daisies and lotus flowers at different depths, with halation and
// grain. Built from the same pieces as the meadow (paint.js). Run through backdrops.mjs.
(() => {
const {BLADE, bush, blade, lotus, daisy, fbm, hash, hex, mix, ramp, css, clamp, rnd, range, setSeed} = window.teresisPaint.kit;

const MOODS = {
  // clear morning: the deepest blue Teresis uses, only ever behind cards
  day: {
    sky: [[0, '#3d78b8'], [.45, '#74a9d2'], [.72, '#cfe3e4'], [1, '#e9efd2']],
    cloud: ['#ffffff', .75], tint: '#8fb6c9', haze: .1, shade: 0, petal: '#fffaf0', gold: '#f2bd4c', glow: '#ffb46a',
  },
  // late sun: blue falling into peach and ochre
  dusk: {
    sky: [[0, '#3b5a93'], [.34, '#7f87b8'], [.54, '#e2a99a'], [.7, '#f6c98e'], [1, '#d9af5b']],
    cloud: ['#ffc9a0', .8], tint: '#6d5a62', haze: .06, shade: .42, petal: '#ffe3c4', gold: '#ffb347', glow: '#ff9552',
  },
  // after dark: the ink green of the footer, with the flowers still holding light
  night: {
    sky: [[0, '#0a2230'], [.45, '#0f3540'], [.75, '#16463f'], [1, '#0c2b1f']],
    cloud: ['#4f8584', .4], tint: '#0c2b1f', haze: .04, shade: .66, petal: '#cfe3da', gold: '#e8b455', glow: '#d9af5b',
  },
  // pale midday, the hero's own sky, for wide panels
  meadow: {
    sky: [[0, '#d5e8ee'], [.5, '#eef5f2'], [.8, '#fdf6e3'], [1, '#e6edc8']],
    cloud: ['#ffffff', .95], tint: '#cfe0d3', haze: .22, shade: 0, petal: '#fffaf0', gold: '#f0bc4e', glow: '#ffb46a',
  },
};

const make = (w, h) => { const c = document.createElement('canvas'); c.width = w; c.height = h; return [c, c.getContext('2d', {willReadFrequently: true})]; };

// Draws a layer larger than the frame, then blurs it into place, so no edge turns dark.
function layer(out, W, H, blur, draw, alpha = 1) {
  const pad = Math.ceil(blur * 3);
  const [c, g] = make(W + pad * 2, H + pad * 2);
  g.translate(pad, pad);
  draw(g, pad);
  out.save();
  out.filter = blur ? `blur(${blur}px)` : 'none';
  out.globalAlpha = alpha;
  out.drawImage(c, -pad, -pad);
  out.restore();
}

function field(g, W, H, top, count, len, width, mood, light = .56) {
  const shade = hex('#0c2b1f'), tint = hex(mood.tint);
  const items = [];
  for (let i = 0; i < count; i++) {
    const x = rnd() * (W + 80) - 40;
    const crest = top + Math.sin(x / W * 5.4 + 1.2) * H * .035;
    items.push({x, y: crest + Math.pow(rnd(), 1.1) * (H + len - crest)});
  }
  items.sort((a, b) => a.y - b.y);
  for (const it of items) {
    const near = clamp((it.y - top) / (H - top));
    const t = clamp(light + (fbm(it.x / 190, it.y / 80) - .5) * 1.6 - near * .28 + (rnd() - .5) * .18);
    const colour = (v) => mix(mix(ramp(BLADE, v), tint, mood.haze * (1 - near)), shade, mood.shade);
    blade(g, it.x, it.y, len * range(.55, 1.4), (fbm(it.x / 120, it.y / 90) - .42) * len, width * range(.7, 1.3), colour(t - .2), colour(t + .17));
  }
}

// The grass set in type, cell by cell, as on the front page.
function ascii(out, source, W, H, cell, mood) {
  const cw = cell, ch = Math.round(cell * 1.45);
  const [small, s] = make(Math.ceil(W / cw), Math.ceil(H / ch));
  s.drawImage(source, 0, 0, small.width, small.height);
  const data = s.getImageData(0, 0, small.width, small.height).data;
  out.font = `${Math.round(ch * .96)}px "Fragment Mono", monospace`;
  out.textAlign = 'center';
  out.textBaseline = 'middle';
  out.lineWidth = Math.max(.6, cw * .07);
  for (let row = 0; row < small.height; row++) {
    for (let col = 0; col < small.width; col++) {
      const i = (row * small.width + col) * 4;
      const a = data[i + 3] / 255;
      if (a < .3) continue;
      const base = [data[i], data[i + 1], data[i + 2]];
      const lum = (base[0] * .3 + base[1] * .59 + base[2] * .11) / 255;
      const r = hash(col, row);
      const glyph = lum < .2 && r > .45 ? (r < .72 ? ':' : ';') : r < .2 ? '/' : r < .32 ? '\\' : r < .62 ? '|' : r < .76 ? '!' : r < .88 ? '(' : ')';
      const over = base.map((v) => 255 - (255 - Math.min(255, v * (1.34 - mood.shade * .1))) * (1 - .08 * (1 - mood.shade)));
      out.fillStyle = out.strokeStyle = css(over, clamp(a * 1.4));
      out.fillText(glyph, col * cw + cw / 2, row * ch + ch / 2);
      out.strokeText(glyph, col * cw + cw / 2, row * ch + ch / 2);
    }
  }
}

// close to the lens a daisy needs fewer, fatter petals to stay a daisy once blurred
function head(g, x, y, r, mood, gold) {
  if (gold) lotus(g, x, y, r * 2.5, mood.gold);
  else daisy(g, x, y, r, r > 40 ? 9 : 11 + Math.floor(rnd() * 3), mood.petal, mood.gold);
}

// A flower on its stem.
function flower(g, x, y, r, H, mood, gold) {
  g.strokeStyle = css(mix(hex('#4f8a3f'), hex('#0c2b1f'), mood.shade), .9);
  g.lineWidth = Math.max(1.5, r * .12);
  g.lineCap = 'round';
  g.beginPath();
  g.moveTo(x + range(-1.6, 1.6) * r, Math.min(H + r, y + r * 6));
  g.quadraticCurveTo(x + range(-.7, .7) * r, y + r * 2, x, y);
  g.stroke();
  head(g, x, y, r, mood, gold);
}

function clouds(g, W, H, mood, name) {
  const [colour, alpha] = mood.cloud;
  const puff = (x, y, rx, ry, a) => {
    g.fillStyle = css(hex(colour), a);
    g.beginPath(); g.ellipse(x, y, rx, ry, 0, 0, 6.2832); g.fill();
  };
  const heaps = name === 'meadow' ? [[.08, .32], [.34, .2], [.72, .27], [.95, .38]] : [[.04, .46], [.9, .24], [.66, .5]];
  for (const [cx, cy] of heaps) {
    for (let i = 0; i < 46; i++) {
      const u = rnd() * 2 - 1;
      puff(cx * W + u * H * .26, cy * H - rnd() * (1 - u * u) * H * .11, range(.025, .07) * H, range(.02, .052) * H, alpha * range(.18, .4));
    }
  }
  if (name === 'dusk') {                         // small clouds lit from below
    for (let i = 0; i < 520; i++) {
      const x = rnd() * W, y = H * range(.4, .7);
      if (fbm(x / 130, y / 60) < .52) continue;
      puff(x, y, range(6, 26), range(3, 11), range(.35, .8));
    }
  }
}

function grain(g, W, H, strength) {
  const image = g.getImageData(0, 0, W, H), d = image.data;
  for (let i = 0; i < d.length; i += 4) {
    const n = (rnd() + rnd() - 1) * strength;
    d[i] += n; d[i + 1] += n; d[i + 2] += n;
  }
  g.putImageData(image, 0, 0);
}

// Change the tree line with the light. Keep the middle open behind the interface.
const winterScenes = {
  day: {sky: ['#8fb3b4', '#fbeecd'], grove: [[.2,.36,.4],[.97,.5,.14],[.1,.7,0]], lit: [2], homes: [[.62,.735,.12]]},
  dusk: {sky: ['#4f7274', '#ffc37e'], shade: .2, grove: [[.12,.46,.32],[.72,.36,.26],[.9,.68,0]], lit: [2], homes: [[.4,.73,.11]]},
  night: {sky: ['#08211b', '#1f5347'], shade: .7, grove: [[.03,.5,.2],[.93,.42,.22],[.83,.64,0],[.13,.72,0]], lit: [2, 3], homes: [[.47,.735,.1]]},
  meadow: {sky: ['#a9c6c4', '#fbeccb'], grove: [[.2,.36,.42],[.78,.38,.34],[.99,.5,.08],[.065,.74,0],[.935,.8,0]], lit: [3, 4], homes: [[.27,.73,.12]]},
  portrait: {sky: ['#a9c6c4', '#fbeccb'], grove: [[.19,.43,.4],[.02,.62,.06],[.9,.66,0]], lit: [2], homes: [[.42,.735,.11]]},
  'night-wide': {sky: ['#08211b', '#1f5347'], shade: .7, grove: [[.16,.4,.3],[.8,.42,.26],[.045,.72,0],[.955,.8,0],[.26,.5,.06]], lit: [2, 3], homes: [[.36,.735,.1]]},
  'dusk-wide': {sky: ['#1f4347', '#e39d5f'], shade: .2, grove: [[.2,.4,.32],[.76,.36,.26],[.05,.74,0],[.95,.78,0]], lit: [2, 3], homes: [[.3,.73,.11]]},
  faq: {sky: ['#5b8283', '#ffd293'], shade: .1, grove: [[.5,.3,.4],[.96,.5,.12],[.04,.4,.1],[.79,.74,0]], lit: [3], homes: [[.34,.75,.19]], gifts: [[.64,.87,.09,.075,0],[.695,.885,.065,.105,1]]},
};

function winterBackdrop(canvas, name, W, H, seed) {
  const scene = winterScenes[name];
  canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d', {willReadFrequently: true});
  const sky = g.createLinearGradient(0, 0, 0, H * .57);
  sky.addColorStop(0, scene.sky[0]);
  sky.addColorStop(1, scene.sky[1]);
  g.fillStyle = sky;
  g.fillRect(0, 0, W, H);
  setSeed(seed);
  layer(g, W, H, 24, c => clouds(c, W, H, MOODS[name.replace('-wide', '')] ?? MOODS.meadow, name), .34);
  if (name.startsWith('dusk') || name === 'faq') {
    g.fillStyle = '#fff2c9';
    g.beginPath();
    g.arc(W * (name === 'faq' ? .29 : .76), H * .36, H * .052, 0, 2 * Math.PI);
    g.fill();
  }
  const [trees] = make(W, H);
  window.paintWinter(trees, W, H, {...scene, seed});
  g.filter = `blur(${name === 'faq' ? .6 : 2.4}px)`;
  g.drawImage(trees, -10, 0, W + 20, H + 10);
  g.filter = 'none';
  g.textAlign = 'center';
  for (let i = 0; i < W * H / 4600; i++) {
    g.fillStyle = css(hex('#fffaf0'), range(.24, .82));
    g.font = `${range(10, 25)}px "Fragment Mono"`;
    g.fillText(rnd() < .25 ? '*' : '.', rnd() * W, rnd() * H);
  }
  grain(g, W, H, 16);
}

function backdrop(canvas, name, W, H, seed) {
  name = name.replace('-wide', '');
  const mood = MOODS[name];
  setSeed(seed);
  canvas.width = W; canvas.height = H;
  const g = canvas.getContext('2d', {willReadFrequently: true});
  const u = H / 1200;

  const sky = g.createLinearGradient(0, 0, 0, H);
  for (const [at, colour] of mood.sky) sky.addColorStop(at, colour);
  g.fillStyle = sky;
  g.fillRect(0, 0, W, H);
  layer(g, W, H, 22 * u, (c) => clouds(c, W, H, mood, name));

  // the far hedge, well out of focus
  layer(g, W, H, 9 * u, (c) => {
    const shade = hex('#0c2b1f');
    const n = Math.round(W / (130 * u));
    for (let i = 0; i <= n; i++) {
      const x = (i + range(-.3, .3)) * W / n;
      const edge = Math.abs(x / W - .5) * 2;
      bush(c, x, H * .75, range(150, 250) * u, (range(70, 130) + edge * edge * 190) * u, mood.haze + .12, 9 * u);
    }
    if (mood.shade) {
      c.globalCompositeOperation = 'source-atop';
      c.fillStyle = css(shade, mood.shade);
      c.fillRect(-100, -100, W + 200, H + 200);
    }
  });

  // grass in type: the painting dimmed underneath, the characters in its own colours on top
  const [grass, gg] = make(W, H);
  field(gg, W, H, H * .69, Math.round(W * 6.5), 48 * u, 8 * u, mood);
  const [under, ug] = make(W, H);
  ug.drawImage(grass, 0, 0);
  ug.globalCompositeOperation = 'source-atop';
  const dim = ug.createLinearGradient(0, H * .66, 0, H);
  dim.addColorStop(0, 'rgba(12,43,31,.1)');
  dim.addColorStop(1, 'rgba(12,43,31,.55)');
  ug.fillStyle = dim;
  ug.fillRect(0, 0, W, H);
  g.drawImage(under, 0, 0);
  ascii(g, grass, W, H, Math.max(10, Math.round(18 * u)), mood);

  // flowers, back to front: small and soft, then sharp, then large and close to the lens
  const lights = [];
  const scatter = (blur, count, y0, y1, r0, r1, goldShare, sides = false) => {
    layer(g, W, H, blur, (c) => {
      for (let i = 0; i < count; i++) {
        let fx = rnd();
        if (sides) fx = (i % 2 ? .02 + fx * .26 : .98 - fx * .26);
        const x = fx * W, y = H * range(y0, y1), r = range(r0, r1) * u, gold = rnd() < goldShare;
        flower(c, x, y, r, H, mood, gold);
        lights.push({x, y, r, blur});
      }
    });
  };
  scatter(4 * u, Math.round(W / 30 / u), .71, .85, 8, 15, .4);
  scatter(1.2 * u, Math.round(W / 115 / u), .76, .92, 24, 40, .3);
  scatter(5 * u, Math.round(W / 220 / u), .84, 1, 48, 68, .2);
  scatter(12 * u, name === 'meadow' ? 4 : 3, .74, .96, 95, 135, 0, true);

  // halation: light bleeding warm around the blooms, as on film
  g.save();
  g.globalCompositeOperation = 'screen';
  layer(g, W, H, 30 * u, (c) => {
    for (const f of lights) {
      c.fillStyle = css(hex(mood.glow), f.blur > 10 * u ? .14 : .3);
      c.beginPath(); c.arc(f.x, f.y, f.r * 1.5, 0, 6.2832); c.fill();
    }
  }, name === 'night' ? .75 : .6);
  g.restore();

  grain(g, W, H, name === 'night' ? 15 : 19);
}

// The nearest flowers sit in front of the ASCII field. Leave the middle low so
// that daisies planted by a visitor can still be seen across the whole scene.
function foreground(canvas) {
  const W = canvas.width = 2400;
  const H = canvas.height = 350;
  const g = canvas.getContext('2d', {willReadFrequently: true});
  const mood = MOODS.meadow;
  setSeed(93);
  const edge = (x) => Math.pow(Math.abs(2 * x / W - 1), 2);
  for (const [blur, count, radius] of [[1.6, 100, 12], [1, 42, 23], [4, 16, 38]]) {
    layer(g, W, H, blur, (c) => {
      for (let i = 0; i < 900; i++) {
        const x = range(-30, W + 30);
        const length = range(.1, 1) * (65 + edge(x) * 180);
        blade(c, x, H + 16, length, range(-.35, .45) * length, range(2, 10),
          BLADE[0], ramp(BLADE, range(.32, .92)));
      }
      for (let i = 0; i < count; i++) {
        const x = rnd() * W;
        const y = H - range(0, 80 + edge(x) * 150);
        flower(c, x, y, range(.5, 1.1) * radius, H, mood, rnd() < .24);
      }
    });
  }
  layer(g, W, H, 12, (c) => {
    for (const [x, y, r] of [[24, 163, 92], [388, 344, 69], [1920, 320, 83], [2260, 142, 76], [2390, 234, 128]]) {
      flower(c, x, y, r, H, mood, false);
    }
  });
  grain(g, W, H, 17);
}

window.teresisBackdrop = {backdrop, winterBackdrop, foreground, MOODS};
})();
