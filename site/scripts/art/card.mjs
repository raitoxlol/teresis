// The 1200 x 630 link preview: the hero without its controls, with the lockup. Uses the last build by default:
//   PLAYWRIGHT=... CHROMIUM=... node scripts/art/card.mjs [http://localhost:4173/teresis/]
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const require = createRequire(import.meta.url);
const {chromium} = require(process.env.PLAYWRIGHT ?? 'playwright');
const base = process.argv[2] ?? 'http://localhost/teresis/';

const browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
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
  html[data-type="software"]{--nav:0px}
  header.nav,.opening .btn-row,.opening .garden,.opening__copy p{display:none!important}
  main>section.opening:first-child>.wrap{min-height:630px}
  .opening .wordmark{font-size:34px;margin-bottom:52px}
  .opening h1{font-size:96px}
`});
await page.evaluate(async () => {
  document.querySelector('.opening__copy').prepend(document.querySelector('.nav .wordmark'));
  await Promise.all([document.fonts.ready, document.querySelector('.lotus-print img').decode()]);
});
await page.screenshot({path: resolve(import.meta.dirname, '../../public/og-card.png')});
await browser.close();
