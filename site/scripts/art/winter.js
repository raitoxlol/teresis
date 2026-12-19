// Run paint.mjs --winter. Keep the centre clear for the visitor's lights.
window.paintWinter = (canvas, W, H, {seed, grove, shade = 0}) => {
  const {blade, fbm, hex, mix, css, range, rnd, setSeed} = window.teresisPaint.kit;
  setSeed(seed);
  canvas.width = W;
  canvas.height = H;
  const g = canvas.getContext('2d');
  const flowers = [];
  const snow = hex('#f5faf6');
  const pine = hex('#0c382e');
  const tall = W < 1500;

  function ridge(y, colour) {
    g.fillStyle = colour;
    g.beginPath();
    g.moveTo(0, H);
    for (let x = 0; x <= W; x += 2) g.lineTo(x, y(x));
    g.lineTo(W, H);
    g.fill();
  }

  function fir(x, base, h, haze, lit = false) {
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
        const green = mix(ink, snow, range(0, .18));
        const frost = range(.55, .98);
        for (let j = 0; j <= span; j += 1.5) {
          const t = j / span;
          const px = x + side * j;
          const py = y + drop * (1 - (1 - t) ** 2) + h * .035 * (fbm(px / 16, i) - .5);
          const len = h * (.13 - t * .1) * range(.7, 1.3);
          blade(g, px, py, -len, side * len * .42, 5, green, ink);
          blade(g, px, py + len * .34, len * range(.34, .56), side * 3, 5, mix(green, snow, .28), mix(green, snow, frost));
        }
        if (lit && depth > .18 && rnd() < .38) {
          const light = {x: x + side * span * range(.12, .94), y: y + drop, s: range(6, 10), haze: 0};
          flowers.push(light);
          g.fillStyle = '#ffc65c';
          g.beginPath();
          g.arc(light.x, light.y, light.s, 0, Math.PI * 2);
          g.fill();
        }
      }
    }
    if (!grove && lit && x > W / 2) {
      g.save();
      g.translate(x, top - 14);
      g.fillStyle = '#d9af5b';
      g.beginPath();
      for (let i = 0; i < 8; i++) {
        g.lineTo(0, i % 2 ? 8 : 31);
        g.rotate(Math.PI / 4);
      }
      g.fill();
      g.restore();
    }
  }

  for (const [level, haze, phase] of [[.52, .78, 1], [.61, .56, 4]]) {
    const crest = x => H * (level + .044 * Math.sin(x / W * 8 + phase));
    ridge(crest, css(mix(pine, snow, haze)));
    for (let x = 0; x < W; x += range(9, 26)) {
      fir(x, crest(x) + 18, range(50, 205) * fbm(x / 160, phase), haze);
    }
  }
  ridge(x => H * (.62 + .045 * Math.sin(x / W * 6)), '#f6faf5');
  ridge(x => H * (.72 + .06 * Math.sin(x / W * 7 + 3)), '#c5dcd9');
  for (const [position, height, haze] of grove ?? [[.27,.32,.33],[.78,.38,.25],[.04,.57,.22],[.93,.69,.19],
    [.18,.53,.1],[.84,.75,0],[.12,.78,0],[.98,.49,.03],[.016,.46,0]]) {
    fir(position * W, H * .83, H * height * (tall && !grove ? .78 : 1), haze, position === .84 || position === .12);
  }
  const shapes = document.createElement('canvas');
  shapes.width = W;
  shapes.height = H;
  shapes.getContext('2d').drawImage(canvas, 0, 0);
  const drift = x => H * (.79 + .042 * Math.sin(x / W * 8 + .6));
  ridge(drift, '#e6f1ec');
  for (let i = 0; i < W * 3; i++) {
    const x = rnd() * W;
    const y = H * range(.8, 1.08);
    const patch = fbm(x / 120, y / 85);
    if (y < drift(x) || patch < .49) continue;
    blade(g, x, y, range(22, 126) * patch, range(-28, 24), range(2, 7), pine, mix(pine, snow, rnd()));
  }
  if (shade) {
    g.globalCompositeOperation = 'source-atop';
    g.fillStyle = css(hex('#0c3034'), shade);
    g.fillRect(0, 0, W, H);
    for (const {x, y, s} of flowers) {
      g.fillStyle = '#ffda88';
      g.beginPath();
      g.arc(x, y, s, 0, Math.PI * 2);
      g.fill();
    }
  }
  return {flowers, shapes};
};
