// Renders the soft-focus backdrops into public/art. Needs Playwright and a Chromium:
//   PLAYWRIGHT=/path/to/node_modules/playwright CHROMIUM=/usr/bin/chromium node scripts/art/backdrops.mjs
import {readFileSync, writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const here = import.meta.dirname;
const out = resolve(here, '../../public/art');
const mark = readFileSync(resolve(here, '../../../brand/logo/teresis-mark.svg'), 'utf8');
const lotusD = [...mark.matchAll(/ d="([^"]+)"/g)].map((m) => m[1]).join(' ');
const font = readFileSync(resolve(here, '../../src/fonts/fragment-mono.woff2')).toString('base64');

// name: [width, height, seed]
const BACKDROPS = {day: [1200, 1200, 7], dusk: [1200, 1200, 41], night: [1200, 1200, 23], meadow: [2000, 900, 17],
  'night-wide': [2000, 900, 23], 'dusk-wide': [2000, 900, 41]};

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
const page = await browser.newPage();
await page.setContent('<canvas id="c"></canvas>');
await page.evaluate(async ([d, f]) => {
  window.LOTUS_D = d;
  const face = new FontFace('Fragment Mono', `url(data:font/woff2;base64,${f})`);
  document.fonts.add(await face.load());
}, [lotusD, font]);
for (const file of ['paint.js', 'backdrops.js']) await page.addScriptTag({content: readFileSync(resolve(here, file), 'utf8')});
const winter = process.argv.includes('--winter');
if (winter) {
  await page.addScriptTag({content: readFileSync(resolve(here, 'winter.js'), 'utf8')});
  BACKDROPS.portrait = [720, 900, 17];
  BACKDROPS.faq = [753, 595, 28];
  const snow = await page.evaluate(() => {
    const canvas = document.getElementById('c');
    window.winterForeground(canvas);
    return canvas.toDataURL('image/webp', .8);
  });
  writeFileSync(resolve(out, 'winter-foreground.webp'), Buffer.from(snow.split(',')[1], 'base64'));
} else {
  const flowers = await page.evaluate(() => {
    const canvas = document.getElementById('c');
    window.teresisBackdrop.foreground(canvas);
    return canvas.toDataURL('image/webp', .78);
  });
  writeFileSync(resolve(out, 'foreground.webp'), Buffer.from(flowers.split(',')[1], 'base64'));
}
for (const [name, [w, h, seed]] of Object.entries(BACKDROPS)) {
  if (process.argv.includes('--foreground')) break;
  if (process.argv.includes('--wide') && !name.endsWith('-wide')) continue;
  const url = await page.evaluate(([winter, ...args]) => {
    const canvas = document.getElementById('c');
    const paint = winter ? window.teresisBackdrop.winterBackdrop : window.teresisBackdrop.backdrop;
    paint(canvas, ...args);
    return canvas.toDataURL('image/webp', .66);
  }, [winter, name, w, h, seed]);
  const bytes = Buffer.from(url.split(',')[1], 'base64');
  const file = name === 'faq' ? 'still-faq' : name === 'portrait' ? 'backdrop-meadow-portrait' : `backdrop-${name}`;
  const path = `${winter ? 'winter-' : ''}${file}.webp`;
  writeFileSync(resolve(out, path), bytes);
  console.log(path, `${w}x${h}`, `${Math.round(bytes.length / 1024)} KB`);
}
await browser.close();
