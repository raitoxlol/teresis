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
    bushesBack: [[.13, .66, 330, 190], [.9, .65, 300, 170], [.31, .66, 120, 62], [.69, .65, 140, 70]],
    bushes: [[.015, .8, 330, 330], [.1, .8, 230, 190], [.2, .79, 150, 100], [.985, .8, 350, 360], [.89, .8, 220, 180], [.8, .79, 140, 90]],
  },
  tall: {
    W: 1100, H: 900, seed: 29,
    skyline: {far: .46, mid: .58, near: .73},
    bushesBack: [[.2, .64, 260, 160], [.86, .63, 240, 150]],
    bushes: [[0, .79, 250, 270], [.17, .79, 150, 120], [1, .79, 270, 300], [.82, .79, 160, 120]],
  },
};

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
const page = await browser.newPage();
await page.setContent('<canvas id="c"></canvas>');
await page.evaluate((d) => { window.LOTUS_D = d; }, lotusD);
await page.addScriptTag({content: readFileSync(resolve(here, 'paint.js'), 'utf8')});
const winter = process.argv.includes('--winter');
if (winter) await page.addScriptTag({content: readFileSync(resolve(here, 'winter.js'), 'utf8')});
for (const [name, scene] of Object.entries(SCENES)) {
  const files = await page.evaluate((s) => {
    const canvas = document.getElementById('c');
    const paint = s.winter ? window.paintWinter : window.teresisPaint.paint;
    const {flowers, shapes} = paint(canvas, s.W, s.H, s);
    return {
      [`${s.winter ? 'winter' : 'meadow'}-${s.name}.webp`]: canvas.toDataURL('image/webp', .84),
      [`map-${s.name}.webp`]: window.teresisPaint.maps(canvas, flowers, shapes, s.W, s.H).toDataURL('image/webp', 1),
    };
  }, {...scene, name: winter ? `snow-${name}` : name, winter});
  for (const [file, url] of Object.entries(files)) {
    const bytes = Buffer.from(url.split(',')[1], 'base64');
    writeFileSync(resolve(out, file), bytes);
    console.log(file, `${Math.round(bytes.length / 1024)} KB`);
  }
}
await browser.close();
