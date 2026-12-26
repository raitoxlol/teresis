// The 1200 x 630 link preview: the hero without its controls, with the lockup. Uses the last build by default:
//   PLAYWRIGHT=... CHROMIUM=... node scripts/art/card.mjs [http://localhost:4173/teresis/]
import {createRequire} from 'node:module';
import {writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const base = process.argv[2] ?? 'http://localhost/teresis/';

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined, args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader']});
const page = await browser.newPage({viewport: {width: 1200, height: 630}, deviceScaleFactor: 1, reducedMotion: 'reduce'});
if (!process.argv[2]) {
  const dist = resolve(import.meta.dirname, '../../dist');
  await page.route('**/*', (route) => {
    const url = route.request().url();
    if (!url.startsWith(base) || url.startsWith(`${base}release/`)) return route.abort();
    return route.fulfill({path: resolve(dist, url.slice(base.length) || 'index.html')});
  });
}
await page.goto(base, {waitUntil: 'networkidle'});
await page.addStyleTag({content: `
  :root{--nav:0px}
  header.nav,.garland,.opening__side,.opening__controls{display:none!important}
  main>section.opening{min-height:0}
  .opening__agent{margin-top:0!important;top:44px;font-size:112px}
  .og-lockup{position:absolute;z-index:3;top:52px;right:64px;height:40px;width:auto}
`});
await page.evaluate((src) => {
  const logo = new Image();
  logo.src = src;
  logo.className = 'og-lockup';
  document.querySelector('.opening').append(logo);
}, `${base}logos/teresis-lockup.svg`);
await page.waitForTimeout(1500);
const winter = await page.locator('.opening[data-winter]').count();
await page.screenshot({path: resolve(import.meta.dirname, winter ? '../../public/og-winter.png' : '../../public/og-card.png')});
if (winter) {
  const poster = await page.evaluate(async (base) => {
    const scene = new Image();
    scene.src = `${base}art/winter-backdrop-meadow.webp`;
    const logo = document.querySelector('.og-lockup');
    await Promise.all([scene.decode(), logo.decode(), document.fonts.ready]);
    const canvas = document.createElement('canvas');
    canvas.width = 1440;
    canvas.height = 810;
    const g = canvas.getContext('2d');
    g.drawImage(scene, 0, 162, 1440, 648);
    const sky = g.createLinearGradient(0, 0, 0, 470);
    sky.addColorStop(0, 'white');
    sky.addColorStop(.36, 'white');
    sky.addColorStop(1, 'rgba(255,255,255,0)');
    g.fillStyle = sky;
    g.fillRect(0, 0, 1440, 540);
    g.drawImage(logo, 612, 126, 216, 56);
    g.fillStyle = '#0c2b1f';
    g.textAlign = 'center';
    g.font = '104px Cormorant';
    g.fillText('Friday or Saturday?', 720, 344);
    return canvas.toDataURL('image/webp', .83);
  }, base);
  writeFileSync(resolve(import.meta.dirname, '../../public/release/winter-north-pier.webp'), Buffer.from(poster.split(',')[1], 'base64'));
}
await browser.close();
