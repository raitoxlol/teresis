// After npm run build. Uses the same PLAYWRIGHT and CHROMIUM options as scripts/art.
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium} = createRequire(import.meta.url)(process.env.PLAYWRIGHT ?? 'playwright');
const dist = resolve(import.meta.dirname, '../dist');
const base = 'http://localhost/teresis/';
const browser = await chromium.launch({
  executablePath: process.env.CHROMIUM || undefined,
  args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader'],
});
const saved = page => page.evaluate(() => JSON.parse(localStorage.getItem('teresis.flowers.v1') ?? '[]'));
const shot = async (page, name) => {
  if (process.env.GALLERY) await page.screenshot({path: resolve(process.env.GALLERY, name + '.png')});
};

async function test(viewport) {
  const page = await browser.newPage({viewport});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  // Use the built files, with a real browser origin for localStorage. No remote requests.
  await page.route('**/*', route => {
    const url = route.request().url();
    if (!url.startsWith(base)) return route.abort();
    const path = new URL(url).pathname.slice('/teresis/'.length) || 'index.html';
    return route.fulfill({path: resolve(dist, path)});
  });
  page.setDefaultTimeout(10000);
  const button = page.locator('.hero .meadow-plant');
  const butterfly = page.locator('.hero .butterfly');
  const flying = page.locator('.hero .butterfly[data-flying]');
  const pause = page.locator('.hero .meadow-pause');
  const still = async () => {
    await page.waitForTimeout(2100);
    assert.equal(await flying.count(), 0);
  };
  const land = async (x, y) => {
    await flying.waitFor();
    await page.waitForFunction(([x,y]) => {
      const box = document.querySelector('.butterfly').getBoundingClientRect();
      return Math.abs(box.left + box.width / 2 - x) < 3 && Math.abs(box.top + box.height / 2 - y) < 24;
    }, [x,y], {timeout: 4800});
  };
  const label = String(viewport.width);
  await page.goto(base);
  await button.waitFor();
  await still();
  assert.deepEqual(await saved(page), []);
  const first = [Math.round(viewport.width * .64), Math.round(viewport.height * .87)];
  const last = [Math.round(viewport.width * .38), Math.round(viewport.height * .83)];
  await page.mouse.click(...first);
  await flying.waitFor();
  await page.waitForTimeout(350);
  await page.mouse.click(...last);
  await land(...last);
  const flowers = await saved(page);
  assert.equal(flowers.length, 2);
  await page.reload();
  await button.waitFor();
  await shot(page, label + '-sky');
  await land(...last);
  assert.equal(await button.innerText(), 'Plant another');
  assert.deepEqual(await saved(page), flowers);
  await shot(page, label + '-return');
  await flying.waitFor({state:'detached'});
  assert((await butterfly.boundingBox()).y < viewport.height * .55);
  await pause.click();
  await button.click();
  assert.equal((await saved(page)).length, 3);
  assert.equal(await flying.count(), 0);
  await pause.click();
  await page.reload();
  await button.waitFor();
  await button.click();
  await flying.waitFor();
  await page.waitForTimeout(430);
  await pause.click();
  await page.waitForTimeout(160);
  const frozen = await butterfly.boundingBox();
  await page.waitForTimeout(1500);
  assert.deepEqual(await butterfly.boundingBox(), frozen);
  await pause.click();
  await flying.waitFor({state:'detached'});
  assert.equal((await saved(page)).length, 4);
  await page.emulateMedia({reducedMotion:'reduce'});
  await page.reload();
  await button.waitFor();
  await still();
  await button.click();
  assert.equal(await flying.count(), 0);
  assert.equal((await saved(page)).length, 5);
  assert.deepEqual(errors, []);
  await page.close();
  console.log(label, 'passed: fresh, retarget, reload, landing, storage, pause, reduced motion');
}
try {
  await test({width:1280,height:800});
  await test({width:390,height:844});
} finally {
  await browser.close();
}
