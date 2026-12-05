// Fetches the two Fontshare faces (ITF Free Font License) into public/fonts at build time.
// The license allows self-hosting on our own site but not redistribution through a repository,
// so the files are downloaded here and never committed (public/fonts is gitignored).
// Each face is the variable file, pinned by URL; if Fontshare ever moves it, the script asks the
// Fontshare CSS API for the variable face again. A missing face fails the build: shipping the
// system sans as the display face is worse than keeping the last good deploy.
import {existsSync, mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

const out = resolve(import.meta.dirname, '../public/fonts');
const faces = [
  {
    file: 'clash-grotesk.woff2',
    slug: 'clash-grotesk@1',
    weight: '200 700',
    url: 'https://cdn.fontshare.com/wf/5TRO2J3HJNIQODLQ4CTSMGSLAWSE5YUY/GHXENXHZCDIOE5E73364PNNASRNO3JVW/GLZTRU2GIKPV5HYT3E6HDLWOXAWPNZDV.woff2',
  },
  {
    file: 'switzer.woff2',
    slug: 'switzer@1',
    weight: '100 900',
    url: 'https://cdn.fontshare.com/wf/HJHZ26OECMTXRH7JXPFC7EVIHDSLT2RA/LJRNLR7WCPF3PY3SZ7B2LHNUTQMFNCHL/4MCJYGQDIOOXHWSIIB2OYNDBEALJSOGN.woff2',
  },
];

async function woff2(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`HTTP ${response.status} for ${url}`);
  const bytes = Buffer.from(await response.arrayBuffer());
  if (bytes.subarray(0, 4).toString('latin1') !== 'wOF2') throw new Error(`not a woff2 file: ${url}`);
  return bytes;
}

async function discover(face) {
  const css = await (await fetch(`https://api.fontshare.com/v2/css?f[]=${face.slug}&display=swap`)).text();
  for (const block of css.split('@font-face').slice(1)) {
    const src = block.match(/url\('([^']+\.woff2)'\)/);
    if (src && block.includes(`font-weight: ${face.weight};`) && block.includes('font-style: normal')) {
      return src[1].startsWith('//') ? `https:${src[1]}` : src[1];
    }
  }
  throw new Error(`no variable woff2 (weight ${face.weight}) in the Fontshare CSS for ${face.slug}`);
}

mkdirSync(out, {recursive: true});
for (const face of faces) {
  const target = resolve(out, face.file);
  if (existsSync(target)) continue;
  let bytes;
  try {
    bytes = await woff2(face.url);
  } catch (pinned) {
    console.warn(`fonts: pinned ${face.file} failed (${pinned.message}); asking the Fontshare CSS API`);
    bytes = await woff2(await discover(face));
  }
  writeFileSync(target, bytes);
  console.log(`fonts: fetched ${face.file}`);
}
