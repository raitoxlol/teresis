// The Christmas meadow. Run paint.mjs --winter. Keep the centre clear for the visitor's stars.
window.paintWinter = (canvas, W, H, {seed, grove, behind = [], split = false, lit = [], homes = [], gifts = [], shade = 0}) => {
  const {blade, fbm, hex, mix, css, range, rnd, setSeed} = window.teresisPaint.kit;
  setSeed(seed);
  canvas.width = W;
  canvas.height = H;
  const g = canvas.getContext('2d');
  const flowers = [];
  const snow = hex('#f7faf4');
  const pine = hex('#0b3325');
  const BERRY = '#a8202d';
  const GOLD = '#d9af5b';
  const FLAME = '#ffcd6b';
  // Anything that gives off light is painted again after the evening shade.
  const warm = [];
  const glow = (paint) => { paint(); warm.push(paint); };
  const u = H / 900;

  // Candlelight on the dark side of the day.
  function aura(x, y, r, strength) {
    const light = g.createRadialGradient(x, y, 0, x, y, r);
    light.addColorStop(0, `rgba(255,186,84,${strength})`);
    light.addColorStop(1, 'rgba(255,186,84,0)');
    g.fillStyle = light;
    g.fillRect(x - r, y - r, r * 2, r * 2);
  }

  function dot(x, y, r, colour) {
    g.fillStyle = colour;
    g.beginPath();
    g.arc(x, y, r, 0, Math.PI * 2);
    g.fill();
  }

  function shape(points, colour) {
    g.fillStyle = colour;
    g.beginPath();
    for (const [x, y] of points) g.lineTo(x, y);
    g.fill();
  }

  function ridge(y, colour) {
    g.fillStyle = colour;
    g.beginPath();
    g.moveTo(0, H);
    for (let x = 0; x <= W; x += 2) g.lineTo(x, y(x));
    g.lineTo(W, H);
    g.fill();
  }

  function bauble(x, y, r, colour) {
    dot(x, y, r, colour);
    g.save();
    g.beginPath();
    g.arc(x, y, r, 0, Math.PI * 2);
    g.clip();
    dot(x + r * .5, y + r * .55, r, 'rgba(12,43,31,.26)');
    g.restore();
    dot(x - r * .34, y - r * .36, r * .24, 'rgba(255,246,221,.9)');
    g.fillStyle = GOLD;
    g.fillRect(x - r * .22, y - r * 1.3, r * .44, r * .4);
  }

  // Strings of light draped round the cone, with baubles in the gaps.
  function dress(x, top, h) {
    const wide = y => h * (.02 + (y - top) / h * .235);
    const strings = Math.max(4, Math.round(h / 92));
    for (let i = 0; i < strings; i++) {
      const y0 = top + h * (.15 + .66 * i / (strings - 1));
      const tilt = (i % 2 ? -1 : 1) * h * .025;
      const half = wide(y0) * .97;
      const at = t => [x + (t * 2 - 1) * half, y0 + tilt * (t * 2 - 1) + h * .052 * 4 * t * (1 - t)];
      g.strokeStyle = GOLD;
      g.lineWidth = Math.max(1.5, h / 260);
      g.beginPath();
      for (let t = 0; t <= 1.001; t += .05) g.lineTo(...at(t));
      g.stroke();
      const bulbs = Math.max(3, Math.round(half / (h * .03)));
      for (let j = 0; j <= bulbs; j++) {
        const [bx, by] = at((j + .25) / (bulbs + .5));
        const s = Math.max(3.2, h * .0098);
        flowers.push({x: bx, y: by, s, haze: 0});
        if (shade > .5) warm.push(() => aura(bx, by, s * 7, .2));
        glow(() => dot(bx, by, s, FLAME));
      }
      if (i === strings - 1) continue;
      const balls = 1 + Math.round(half / (h * .058));
      for (let j = 0; j < balls; j++) {
        const t = (j + .5 + (i % 2 ? .2 : -.2)) / balls;
        const [bx, by] = at(t);
        const r = h * range(.0155, .021);
        const colour = (i + j) % 4 === 3 ? GOLD : (i * 2 + j) % 7 === 5 ? '#f1e9d6' : BERRY;
        glow(() => bauble(bx, by + h * .06, r, colour));
      }
    }
    flowers.push({x, y: top - h * .012, s: h * .03, haze: .2, glow: true});
    glow(() => {
      g.save();
      g.translate(x, top - h * .012);
      g.fillStyle = '#e9b548';
      g.beginPath();
      for (let i = 0; i < 16; i++) {
        g.lineTo(0, -h * (i % 2 ? .012 : i % 4 ? .026 : i % 8 ? .042 : .055));
        g.rotate(Math.PI / 8);
      }
      g.fill();
      g.restore();
    });
  }

  function fir(x, base, h, haze, dressed = false) {
    const top = base - h;
    const ink = mix(pine, snow, haze);
    blade(g, x, base, h, 0, h * .04, ink, ink);
    // Uneven whorls, with a shelf of snow on each upper bough.
    const tiers = Math.ceil(8 + h / 64);
    for (let i = tiers; i > 0; i--) {
      const depth = i / tiers;
      const y = top + depth * h * .83;
      for (const side of [-1, 1]) {
        const span = h * (.016 + depth * .22) * range(.74, 1.12);
        const drop = span * range(.35, .65);
        const green = mix(ink, snow, range(0, dressed ? .07 : .15));
        const frost = dressed ? range(.2, .62) : range(.45, .92);
        for (let j = 0; j <= span; j += 1.5) {
          const t = j / span;
          const px = x + side * j;
          const py = y + drop * (1 - (1 - t) ** 2) + h * .035 * (fbm(px / 16, i) - .5);
          const len = h * (.13 - t * .1) * range(.7, 1.3) * Math.min(1, .3 + depth * 2.1);
          blade(g, px, py, -len, side * len * .42, 5, green, ink);
          blade(g, px, py + len * .34, len * range(.34, .56), side * 3, 5, mix(green, snow, dressed ? .08 : .2), mix(green, snow, frost));
        }
      }
    }
    if (dressed) dress(x, top, h);
  }

  // A red timber house with snow on the roof and someone home.
  function home(x, base, s) {
    const w = s * 1.5, h = s * .62;
    const pool = () => {
      g.save();
      g.translate(0, base * .72);
      g.scale(1, .28);
      aura(x, base, s * 1.5, .6);
      g.restore();
    };
    pool();
    if (shade > .5) {
      warm.push(() => {
        pool();
        g.fillStyle = 'rgba(150,28,38,.5)';
        g.fillRect(x - w / 2, base - h + s * .05, w, h - s * .05);
        aura(x, base - s * .3, s * 1.1, .34);
        g.fillStyle = '#123a2a';
        g.fillRect(x - s * .105, base - s * .43, s * .21, s * .43);
      });
    }
    for (let i = 0; i < 26; i++) {
      const up = i / 26;
      dot(x + w * .24 + Math.sin(up * 5) * s * .1 + up * up * s * .42, base - h - s * (.82 + up * 1.15), s * (.045 + up * .12), `rgba(247,250,244,${.3 * (1 - up)})`);
    }
    g.fillStyle = '#5f1a20';
    g.fillRect(x + w * .17, base - h - s * .74, s * .19, s * .5);
    g.fillStyle = '#fbfdf9';
    g.fillRect(x + w * .17 - s * .03, base - h - s * .79, s * .25, s * .09);
    g.fillStyle = '#8f2029';
    g.fillRect(x - w / 2, base - h, w, h + 4);
    g.strokeStyle = 'rgba(70,14,20,.34)';
    g.lineWidth = Math.max(1, s * .012);
    for (let i = 1; i < 18; i++) {
      g.beginPath();
      g.moveTo(x - w / 2 + w * i / 18, base - h);
      g.lineTo(x - w / 2 + w * i / 18, base);
      g.stroke();
    }
    shape([[x - w * .6, base - h + s * .05], [x - w * .42, base - h - s * .56], [x + w * .42, base - h - s * .56], [x + w * .6, base - h + s * .05]], '#fbfdf9');
    shape([[x - w * .6, base - h + s * .05], [x + w * .6, base - h + s * .05], [x + w * .585, base - h], [x - w * .585, base - h]], '#b9d2cf');
    g.fillStyle = '#f1e9d6';
    g.fillRect(x - w / 2, base - h + s * .05, s * .05, h);
    g.fillRect(x + w / 2 - s * .05, base - h + s * .05, s * .05, h);
    g.fillRect(x - s * .145, base - s * .47, s * .29, s * .47);
    g.fillStyle = '#123a2a';
    g.fillRect(x - s * .105, base - s * .43, s * .21, s * .43);
    dot(x, base - s * .29, s * .062, BERRY);
    dot(x, base - s * .29, s * .03, '#123a2a');
    for (const side of [-1, 1]) {
      const wx = x + side * w * .3, wy = base - s * .3, half = s * .125;
      flowers.push({x: wx, y: wy, s: s * .2, haze: .15, glow: true});
      glow(() => {
        g.fillStyle = '#f1e9d6';
        g.fillRect(wx - half - s * .035, wy - half - s * .035, half * 2 + s * .07, half * 2 + s * .07);
        g.fillStyle = FLAME;
        g.fillRect(wx - half, wy - half, half * 2, half * 2);
        g.fillStyle = '#f1e9d6';
        g.fillRect(wx - s * .014, wy - half, s * .028, half * 2);
        g.fillRect(wx - half, wy - s * .014, half * 2, s * .028);
      });
    }
  }

  function gift(x, base, w, h, colour, ribbon) {
    g.fillStyle = colour;
    g.fillRect(x - w / 2, base - h, w, h);
    g.fillStyle = 'rgba(12,43,31,.2)';
    g.fillRect(x + w * .22, base - h, w * .28, h);
    g.fillStyle = ribbon;
    g.fillRect(x - w * .07, base - h, w * .14, h);
    g.fillRect(x - w / 2, base - h * .62, w, w * .1);
    for (const side of [-1, 1]) {
      shape([[x, base - h], [x + side * w * .3, base - h - w * .24], [x + side * w * .34, base - h - w * .02]], ribbon);
    }
    g.fillStyle = 'rgba(251,253,249,.9)';
    g.fillRect(x - w / 2, base - h * .07, w, h * .12);
  }

  for (const [level, haze, phase] of [[.52, .74, 1], [.61, .5, 4]]) {
    const crest = x => H * (level + .044 * Math.sin(x / W * 8 + phase));
    ridge(crest, css(mix(pine, snow, haze)));
    for (let x = 0; x < W; x += range(9, 26)) {
      fir(x, crest(x) + 18, range(50, 205) * fbm(x / 160, phase), haze);
    }
  }
  for (const [position, height, haze, base = .83] of behind) fir(position * W, H * base, H * height, haze);
  // The headline stands here: what is painted from now on is also its mask.
  let back;
  if (split) {
    back = document.createElement('canvas');
    back.width = W;
    back.height = H;
    back.getContext('2d').drawImage(canvas, 0, 0);
    g.clearRect(0, 0, W, H);
  }
  ridge(x => H * (.62 + .045 * Math.sin(x / W * 6)), '#fbf8ee');
  ridge(x => H * (.72 + .06 * Math.sin(x / W * 7 + 3)), '#d3e2da');
  for (const [x, y, s] of homes) home(x * W, y * H, s * H);
  for (const [i, [position, height, haze, base = .83]] of grove.entries()) {
    fir(position * W, H * base, H * height, haze, lit.includes(i));
  }
  for (const [x, y, w, h, kind] of gifts) {
    gift(x * W, y * H, w * H, h * H, [BERRY, '#f1e9d6', '#d9af5b'][kind], [GOLD, BERRY, '#123a2a'][kind]);
  }
  const shapes = document.createElement('canvas');
  shapes.width = W;
  shapes.height = H;
  shapes.getContext('2d').drawImage(canvas, 0, 0);
  const drift = x => H * (.81 + .035 * Math.sin(x / W * 8 + .6));
  ridge(drift, '#eef3ea');
  const sprigs = [];
  for (let i = 0; i < W * 2.6; i++) {
    const x = rnd() * W;
    const y = H * range(.83, 1.08);
    const patch = fbm(x / 120, y / 85);
    if (y < drift(x) + 12 || patch < .5) continue;
    const tall = range(22, 120) * patch * u;
    const lean = range(-28, 24);
    blade(g, x, y, tall, lean, range(2, 7), pine, mix(pine, snow, rnd() * .55));
    if (rnd() < .03 * Math.min(1.2, 1 / u)) sprigs.push([x + lean * .8, y - tall * .84]);
  }
  // Winterberry: small red clusters held above the snow.
  for (const [x, y] of sprigs) {
    for (let i = 0; i < 4; i++) {
      const bx = x + range(-11, 11) * u, by = y + range(-9, 13) * u, r = range(4.2, 6.8) * u;
      glow(() => { dot(bx, by, r, BERRY); dot(bx - r * .3, by - r * .35, r * .25, '#f6c9b8'); });
    }
  }
  let front;
  if (split) {
    front = document.createElement('canvas');
    front.width = W;
    front.height = H;
    front.getContext('2d').drawImage(canvas, 0, 0);
    g.globalCompositeOperation = 'destination-over';
    g.drawImage(back, 0, 0);
    g.globalCompositeOperation = 'source-over';
  }
  if (shade) {
    g.globalCompositeOperation = 'source-atop';
    g.fillStyle = css(hex('#0c2f2a'), shade);
    g.fillRect(0, 0, W, H);
    g.globalCompositeOperation = 'source-over';
    for (const paint of warm) paint();
  }
  return {flowers, shapes, front};
};

// Snow and winterberry close to the lens. The snow runs out to paper white, so a scene can end in the page.
window.winterForeground = (canvas) => {
  const {blade, fbm, hex, mix, range, rnd, setSeed} = window.teresisPaint.kit;
  const W = canvas.width = 2400;
  const H = canvas.height = 350;
  const g = canvas.getContext('2d');
  const pine = hex('#0b3325'), snow = hex('#f7faf4');
  setSeed(57);
  const edge = x => Math.abs(2 * x / W - 1) ** 1.7;
  const drift = (x, lift, phase) => H * (1 - lift) + H * .07 * Math.sin(x / W * 9 + phase) - edge(x) * H * .16;
  for (const [lift, phase, top, size, count, blur] of [[.34, .4, '#dfe9e2', .8, 520, 1.2], [.2, 3.1, '#ffffff', 1.25, 420, 2.4]]) {
    const layer = document.createElement('canvas');
    layer.width = W;
    layer.height = H;
    const c = layer.getContext('2d');
    const berries = [];
    for (let i = 0; i < count; i++) {
      const x = rnd() * W;
      if (fbm(x / 150, phase * 9) < .46 - edge(x) * .2) continue;
      const y = drift(x, lift, phase) + range(4, 34);
      const tall = range(40, 120) * size * (.55 + edge(x) * .9);
      const lean = range(-34, 34);
      blade(c, x, y, tall, lean, range(4, 9) * size, pine, mix(pine, snow, rnd() * .4));
      if (rnd() < .16) berries.push([x + lean * .8, y - tall * .82]);
    }
    for (const [x, y] of berries) {
      for (let i = 0; i < 5; i++) {
        const bx = x + range(-14, 14) * size, by = y + range(-12, 16) * size, r = range(5, 8.5) * size;
        c.fillStyle = '#a8202d';
        c.beginPath(); c.arc(bx, by, r, 0, 7); c.fill();
        c.fillStyle = '#f6c9b8';
        c.beginPath(); c.arc(bx - r * .3, by - r * .35, r * .24, 0, 7); c.fill();
      }
    }
    const fall = c.createLinearGradient(0, H * (1 - lift) - 40, 0, H);
    fall.addColorStop(0, top);
    fall.addColorStop(.75, '#ffffff');
    c.fillStyle = fall;
    c.beginPath();
    c.moveTo(0, H);
    for (let x = 0; x <= W; x += 3) c.lineTo(x, drift(x, lift, phase) + 16 + 5 * fbm(x / 22, phase));
    c.lineTo(W, H);
    c.fill();
    g.filter = `blur(${blur}px)`;
    g.drawImage(layer, -8, 0, W + 16, H + 8);
    g.filter = 'none';
  }
};
