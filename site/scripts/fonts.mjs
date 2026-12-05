// Fetches the two Fontshare faces (ITF Free Font License) into public/fonts at build time.
// The license allows self-hosting on our own site but not redistribution through a repository,
// so the files are downloaded here and never committed (public/fonts is gitignored).
// If Fontshare is unreachable the build continues and the page falls back to system fonts.
import {existsSync, mkdirSync, writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

const out = resolve(import.meta.dirname, '../public/fonts');
const faces = [
  {slug: 'clash-grotesk@1', file: 'clash-grotesk.woff2'},
  {slug: 'switzer@1', file: 'switzer.woff2'},
];

mkdirSync(out, {recursive: true});
for (const face of faces) {
  const target = resolve(out, face.file);
  if (existsSync(target)) continue;
  try {
    const css = await (await fetch(`https://api.fontshare.com/v2/css?f[]=${face.slug}&display=swap`)).text();
    const match = css.match(/url\('([^']+\.woff2)'\)/);
    if (!match) throw new Error('no woff2 URL in the Fontshare CSS');
    const url = match[1].startsWith('//') ? `https:${match[1]}` : match[1];
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    writeFileSync(target, Buffer.from(await response.arrayBuffer()));
    console.log(`fonts: fetched ${face.file}`);
  } catch (error) {
    console.warn(`fonts: could not fetch ${face.file} (${error.message}); using fallback fonts`);
  }
}
