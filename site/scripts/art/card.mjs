// The 1200 x 630 link preview: the hero without its controls, with the lockup. Needs the site served:
//   PLAYWRIGHT=... CHROMIUM=... node scripts/art/card.mjs http://localhost:4173/teresis/
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const base = process.argv[2] ?? 'http://localhost:4173/teresis/';

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined, args: ['--use-gl=angle', '--use-angle=gl', '--ignore-gpu-blocklist']});
const page = await browser.newPage({viewport: {width: 1200, height: 630}, deviceScaleFactor: 1, reducedMotion: 'reduce'});
await page.goto(base, {waitUntil: 'networkidle'});
await page.addStyleTag({content: `
  :root{--nav:0px;--padt:44px;--padb:0px}
  header.nav,.hero__lead,.hero .btn-row,.meadow-pause{display:none}
  .hero h1{margin-top:26px;font-size:100px}
  .og-lockup{height:46px;width:auto;margin-inline:auto}
`});
await page.evaluate((src) => {
  const logo = new Image();
  logo.src = src;
  logo.className = 'og-lockup';
  document.querySelector('.hero h1').before(logo);
}, `${base}logos/teresis-lockup.svg`);
await page.waitForTimeout(1500);
await page.screenshot({path: resolve(import.meta.dirname, '../../public/og-card.png')});
await browser.close();
