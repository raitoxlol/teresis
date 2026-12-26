// Renders the meadow art into public/art. Needs Playwright and a Chromium:
//   PLAYWRIGHT=/path/to/node_modules/playwright CHROMIUM=/usr/bin/chromium node scripts/art/paint.mjs
import {readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const here = import.meta.dirname;
const out = resolve(here, '../../public/art');
const mark = readFileSync(resolve(here, '../../../brand/logo/teresis-mark.svg'), 'utf8');
const lotusD = [...mark.matchAll(/ d="([^"]+)"/g)].map((m) => m[1]).join(' ');

// Fractions of the canvas: [centre x, base y, width, height] per bush, width/height in painting units.
const SCENES = {
  wide: {
    W: 2400, H: 900, seed: 11,
    skyline: {far: .47, mid: .6, near: .75},
    bushesBack: [[.07, .66, 260, 130], [.94, .65, 250, 120], [.31, .66, 120, 62], [.69, .65, 140, 70]],
    // low enough at the sides for the headline to show over them
    bushes: [[-.005, .8, 260, 290], [.075, .8, 170, 130], [.16, .79, 120, 66], [1.0, .8, 270, 310], [.925, .8, 170, 120], [.84, .79, 120, 62]],
  },
  tall: {
    W: 1100, H: 900, seed: 29,
    skyline: {far: .46, mid: .58, near: .73},
    bushesBack: [[.2, .64, 260, 160], [.86, .63, 240, 150]],
    bushes: [[0, .79, 250, 270], [.17, .79, 150, 120], [1, .79, 270, 300], [.82, .79, 160, 120]],
  },
};

// The Christmas paintings: [x, height, haze, base] per fir, as shares of the canvas.
const WIDE = {
  W: 2400, H: 900, seed: 11,
  grove: [[.27,.28,.36], [.755,.33,.28], [.04,.54,.2], [.945,.62,.16], [.2,.46,.12], [.985,.48,.05], [.012,.42,.02], [.12,.75,0], [.86,.77,0]],
  lit: [7, 8],
  homes: [[.345,.735,.12], [.68,.715,.075]],
  gifts: [[.802,.845,.075,.062,0], [.828,.86,.056,.088,1], [.168,.85,.066,.06,0]],
};
const TALL = {
  W: 1100, H: 900, seed: 29,
  grove: [[.2,.3,.34], [.74,.34,.26], [.03,.56,.05], [.97,.42,.12], [.86,.62,0]],
  lit: [4],
  homes: [[.4,.735,.13]],
  gifts: [[.71,.85,.07,.06,0], [.765,.862,.052,.082,1]],
};
// The first screen: open in the middle, where the headline stands behind the snow.
const HERO_WIDE = {
  W: 2400, H: 900, seed: 11, split: true,
  behind: [[.27,.26,.42], [.755,.3,.36], [.5,.2,.5]],
  grove: [[.018,.6,.16], [.985,.66,.12], [.17,.26,.14], [.835,.3,.1], [.055,.8,0,.86], [.948,.84,0,.88]],
  lit: [4, 5],
  homes: [[.405,.79,.135], [.7,.75,.075]],
  gifts: [[.885,.9,.075,.062,0], [.907,.915,.056,.088,1], [.105,.9,.066,.06,0]],
};
const HERO_TALL = {
  W: 1100, H: 900, seed: 29, split: true,
  behind: [[.24,.26,.42], [.7,.3,.36]],
  grove: [[.0,.5,.06], [.17,.24,.14], [.93,.66,0,.86]],
  lit: [2],
  homes: [[.42,.78,.13]],
  gifts: [[.76,.88,.07,.06,0], [.815,.892,.052,.082,1]],
};
const WINTER = {'snow-wide': HERO_WIDE, 'snow-tall': HERO_TALL, 'eve-wide': {...WIDE, shade: .7}, 'eve-tall': {...TALL, shade: .7}};

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
const page = await browser.newPage();
await page.setContent('<canvas id="c"></canvas>');
await page.evaluate((d) => { window.LOTUS_D = d; }, lotusD);
await page.addScriptTag({content: readFileSync(resolve(here, 'paint.js'), 'utf8')});
const winter = process.argv.includes('--winter');
if (winter) await page.addScriptTag({content: readFileSync(resolve(here, 'winter.js'), 'utf8')});
for (const [name, scene] of Object.entries(winter ? WINTER : SCENES)) {
  const files = await page.evaluate((s) => {
    const canvas = document.getElementById('c');
    const paint = s.winter ? window.paintWinter : window.teresisPaint.paint;
    const {flowers, shapes, front} = paint(canvas, s.W, s.H, s);
    return {
      [`${s.winter ? 'winter' : 'meadow'}-${s.name}.webp`]: canvas.toDataURL('image/webp', .84),
      [`map-${s.name}.webp`]: window.teresisPaint.maps(canvas, flowers, shapes, s.W, s.H).toDataURL('image/webp', 1),
      ...(front && {[`front-${s.name}.webp`]: window.teresisPaint.mask(front).toDataURL('image/webp', .8)}),
    };
  }, {...scene, name, winter});
  for (const [file, url] of Object.entries(files)) {
    const bytes = Buffer.from(url.split(',')[1], 'base64');
    writeFileSync(resolve(out, file), bytes);
    console.log(file, `${Math.round(bytes.length / 1024)} KB`);
  }
}
await browser.close();
