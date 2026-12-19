// The 1200 x 630 link preview: the hero without its controls, with the lockup. Uses the last build by default:
//   PLAYWRIGHT=... CHROMIUM=... node scripts/art/card.mjs [http://localhost:4173/teresis/]
import {createRequire} from 'node:module';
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
    if (!url.startsWith(base)) return route.abort();
    return route.fulfill({path: resolve(dist, url.slice(base.length) || 'index.html')});
  });
}
await page.goto(base, {waitUntil: 'networkidle'});
await page.addStyleTag({content: `
  :root{--nav:0px;--padt:44px;--padb:0px}
  header.nav,.hero__lead,.hero .btn-row,.meadow-pause,.meadow-plant,.season{display:none}
  .hero h1{margin-top:40px;font-size:124px}
  .og-lockup{height:38px;width:auto;margin-inline:auto}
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
