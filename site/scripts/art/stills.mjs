// Crops of the living meadow, used as still pictures inside cards. Run with the dev server up:
//   PLAYWRIGHT=... CHROMIUM=... node scripts/art/stills.mjs http://localhost:5173/teresis/
import {writeFileSync} from 'node:fs';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const base = process.argv[2] ?? 'http://localhost:5173/teresis/';
const out = resolve(import.meta.dirname, '../../public/art');
// [x, y, width, height] on a 1440 x 900 rendering of the hero scene; saved at 2x
const CROPS = {'still-left': [0, 390, 430, 480], 'still-field': [505, 420, 430, 480], 'still-right': [1010, 360, 430, 480], 'still-grass': [320, 668, 800, 232], 'still-stage': [80, 340, 1280, 560, .75], 'still-faq': [900, 560, 430, 340]};

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist']});
const page = await browser.newPage({viewport: {width: 1440, height: 900}, deviceScaleFactor: 1.75});
await page.emulateMedia({reducedMotion: 'reduce'});
await page.goto(base, {waitUntil: 'networkidle'});
await page.setContent(`<base href="${base}"><style>html,body{margin:0}canvas{display:block;width:1440px;height:900px}</style><div><div><canvas></canvas></div></div>`);
await page.addScriptTag({type: 'module', content: `
  import {mountMeadow} from '${base}src/meadow.ts';
  await mountMeadow(document.querySelector('canvas'), {art: '${base}art/meadow-wide.webp', map: '${base}art/map-wide.webp', ratio: 2400 / 900, reach: .66, sky: 'hero'});
  window.ready = true;
`});
await page.waitForFunction(() => window.ready);
await page.waitForTimeout(600);
for (const [name, [x, y, w, h, scale = 1]] of Object.entries(CROPS)) {
  const shot = await page.screenshot({clip: {x, y, width: w, height: h}, type: 'png'});
  const url = await page.evaluate(async ([data, scale]) => {
    const image = new Image();
    image.src = 'data:image/png;base64,' + data;
    await image.decode();
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(image.width * scale); canvas.height = Math.round(image.height * scale);
    canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/webp', .72);
  }, [shot.toString('base64'), scale]);
  const bytes = Buffer.from(url.split(',')[1], 'base64');
  writeFileSync(resolve(out, `${name}.webp`), bytes);
  console.log(`${name}.webp`, `${Math.round(bytes.length / 1024)} KB`);
}
await browser.close();
