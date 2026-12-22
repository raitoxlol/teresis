// Tell IndexNow search engines (Bing and others) which pages exist. Run after a deploy:
//   node scripts/indexnow.mjs
// The key is public by design; public/5ec437184e8e9df812ea4eb8f45e1a1a.txt proves this site owns it.
import {readFileSync} from 'node:fs';

const key = '5ec437184e8e9df812ea4eb8f45e1a1a';
const site = 'https://www.raitox.tech/teresis';
const sitemap = readFileSync(new URL('../public/sitemap.xml', import.meta.url), 'utf8');
const urlList = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1]);

const res = await fetch('https://api.indexnow.org/indexnow', {
  method: 'POST',
  headers: {'content-type': 'application/json; charset=utf-8'},
  body: JSON.stringify({host: 'www.raitox.tech', key, keyLocation: `${site}/${key}.txt`, urlList}),
});
console.log(res.status, res.statusText, `${urlList.length} URLs`);
if (!res.ok) process.exit(1);
