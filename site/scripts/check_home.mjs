// Optional production check. From site/ run npm run build, then node scripts/check_home.mjs.
// PLAYWRIGHT and CHROMIUM work as in scripts/art. No external requests or real subscriptions.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {preview} from 'vite';

const {chromium} = createRequire(import.meta.url)(process.env.PLAYWRIGHT || 'playwright');
const server = await preview({preview: {host: '127.0.0.1', port: 0}, logLevel: 'error'});
const url = `http://127.0.0.1:${server.httpServer.address().port}/teresis/`;
const errors = [];
function localOnly(route) {
  const req = route.request();
  if (req.url().startsWith(url) && req.method() === 'GET') return route.continue();
  errors.push(`Unexpected ${req.method()} ${req.url()}`);
  return route.abort();
}

const button = (page, name) => page.getByRole('button', {name, exact: true});
const focused = locator => locator.evaluate(node => document.activeElement === node);
const settled = async page => {
  await page.locator('html[data-ready]').waitFor({state: 'attached'});
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
};

async function checkLayout(page) {
  for (const [width, height] of [[320, 640], [390, 844], [680, 900], [720, 480], [768, 1024], [1024, 768], [1440, 900]]) {
    await page.setViewportSize({width, height});
    await settled(page);
    const issues = await page.evaluate(() => {
      const rect = sel => document.querySelector(sel).getBoundingClientRect();
      const problems = [];
      const intro = rect('.opening__side');
      const agent = rect('.opening__agent');
      const word = rect('.opening__word span');
      if (document.documentElement.scrollWidth > innerWidth) problems.push('page overflow');
      // The opening clips its contents, so a page-width check alone misses a cut-off link.
      if (rect('.opening__side a:last-child').right > innerWidth) problems.push('release link clipped');
      if (innerWidth >= 640 && agent.right > intro.left) problems.push('intro runs into heading');
      if (innerWidth >= 640 && intro.bottom > word.top + word.height * .1) problems.push('actions cover lettering');
      if (rect('.proof__chart h3').bottom > rect('.proof__chart dd span').top) problems.push('score covers chart title');
      const plant = document.querySelector('.meadow-plant');
      if (plant && plant.getBoundingClientRect().right > rect('.meadow-settings').left) problems.push('controls overlap');
      if (innerWidth === 390) {
        const demo = rect('#how');
        if (rect('.versions').bottom - demo.top > innerHeight) problems.push('demo needs another scroll');
      }
      return problems;
    });
    assert.deepEqual(issues, [], `${width} × ${height}: ${issues.join(', ')}`);
  }
}

async function checkDemo(page) {
  await page.setViewportSize({width: 390, height: 844});
  const menu = page.locator('.nav__toggle');
  const demo = page.getByRole('link', {name: 'Demo', exact: true});
  await menu.press('Enter');
  assert(await focused(demo));
  assert(await page.locator('main').evaluate(el => el.inert));
  await page.keyboard.press('Escape');
  assert(await focused(menu));
  await menu.press('Enter');
  await demo.press('Enter');
  assert.equal(await page.locator('main').evaluate(el => el.inert), false);

  const input = page.locator('#share-fact');
  await input.press('Enter');
  assert.equal(await input.getAttribute('aria-invalid'), 'true');
  await button(page, 'Use example').press('Enter');
  assert(await focused(input));
  const example = await input.inputValue();
  await input.press('Enter');
  const reply = page.locator('.conversation .bubble:last-child');
  assert((await reply.innerText()).includes(example));
  await button(page, 'Previous note').tap();
  assert((await reply.innerText()).includes('unsweetened'));
  await button(page, 'Current note').tap();
  await input.fill(example);
  await input.press('Enter');
  assert.equal(await input.getAttribute('aria-invalid'), 'true');
  await page.reload();
  await settled(page);
  assert((await reply.innerText()).includes(example));
  await button(page, 'Reset demo').press('Enter');
  assert.equal(await page.evaluate(() => localStorage.getItem('teresis.fact.v2')), null);
}

async function checkInstall(page) {
  const copy = page.locator('.terminal .copy-button');
  const capture = page.locator('.capture input');
  const height = () => page.locator('.terminal').evaluate(el => el.offsetHeight);
  const initial = await height();
  await capture.check();
  await copy.tap();
  assert((await page.evaluate(() => window.copied)).includes('--no-capture-turns'));
  for (const name of ['MCP clients', 'Try with uv', 'Hermes Agent']) {
    await button(page, name).press('Enter');
    assert.equal(await height(), initial, `${name} moved the following section`);
    await copy.press('Enter');
    const lines = await page.locator('.terminal pre code > span').allTextContents();
    assert.equal(await page.evaluate(() => window.copied), lines.join('\n'));
  }
  assert(await capture.isChecked());
  await page.evaluate(() => { window.deny = true; });
  await copy.press('Enter');
  const selected = await page.locator('dialog[open] textarea').evaluate(el => el.value.slice(el.selectionStart, el.selectionEnd));
  assert.equal(selected, await page.evaluate(() => window.copied));
  assert.equal(await copy.innerText(), 'Copy');
  await page.keyboard.press('Escape');
  assert(await focused(copy));
}

async function checkReleaseNotes(page) {
  const email = page.locator('#rn-email');
  await email.fill('invalid');
  await email.press('Enter');
  assert(await focused(email));
  assert.equal(await email.getAttribute('aria-invalid'), 'true');

  // Hold the response until the visitor has begun editing the field again.
  const endpoint = `${url}api/waitlist`;
  let reply;
  const gate = new Promise(resolve => { reply = resolve; });
  await page.route(endpoint, async route => {
    await gate;
    await route.fulfill({status: 200, json: {}});
  }, {times: 1});
  await email.fill('first@example.org');
  const pending = page.waitForRequest(endpoint);
  await email.press('Enter');
  assert.equal((await pending).method(), 'POST');
  await email.fill('second@example.org');
  reply();
  await page.locator('[data-form-status]').filter({hasText: 'previous address'}).waitFor();
  assert.equal(await email.inputValue(), 'second@example.org');
}

let browser;
try {
  browser = await chromium.launch({executablePath: process.env.CHROMIUM || undefined});
  const page = await browser.newPage({hasTouch: true, reducedMotion: 'reduce'});
  page.setDefaultTimeout(8000);
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', localOnly);
  await page.addInitScript(() => {
    Object.defineProperty(navigator, 'clipboard', {value: {async writeText(text) {
      if (window.deny) throw new Error('Clipboard blocked for this check');
      window.copied = text;
    }}});
  });
  await page.goto(url);
  await checkLayout(page);
  if (await page.locator('.season').count()) {
    await page.locator('.season').click();
    await checkLayout(page);
  }
  await checkDemo(page);
  await checkInstall(page);
  await checkReleaseNotes(page);

  const plain = await browser.newPage({javaScriptEnabled: false, viewport: {width: 390, height: 844}});
  await plain.route('**/*', localOnly);
  await plain.goto(url);
  assert(await plain.locator('.share noscript').isVisible());
  assert.equal(await plain.locator('main button:visible').count(), 0);
  assert((await plain.locator('.terminal pre').innerText()).includes('teresis hermes install'));
  assert((await plain.locator('.install__notes').innerText()).includes('--no-capture-turns'));
  assert(await plain.locator('video[controls]').isVisible());
  assert.deepEqual(errors, []);
  console.log('Home OK · 7 sizes, menu, demo, saved note, reset, installation, clipboard recovery, release notes and no JS');
} finally {
  await browser?.close();
  await server.close();
}
