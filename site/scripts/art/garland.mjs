// Draws the Christmas garland, holly sprig and string of lights as SVG in public/art.
// Plain Node, seeded: node scripts/art/garland.mjs
import {writeFileSync} from 'node:fs';
import {resolve} from 'node:path';

const out = resolve(import.meta.dirname, '../../public/art');
let seed = 25;
const rnd = () => ((seed = (seed * 16807) % 2147483647) - 1) / 2147483646;
const range = (a, b) => a + (b - a) * rnd();
const n = (v) => +v.toFixed(1);
const PINE = ['#0c2b1f', '#123a2a', '#1d5039', '#3b6b4d'];
const svg = (w, h, body) => `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">${body}</svg>\n`;

const berry = (x, y, r) => `<circle cx="${n(x)}" cy="${n(y)}" r="${r}" fill="#a3222e"/><path d="M${n(x)} ${n(y + r)}A${r} ${r} 0 0 0 ${n(x + r)} ${n(y)}Q${n(x + r * .4)} ${n(y + r * .5)} ${n(x)} ${n(y + r)}" fill="#741320"/><circle cx="${n(x - r * .32)}" cy="${n(y - r * .35)}" r="${n(r * .22)}" fill="#f6c9b8"/>`;

// A holly leaf along +x: scalloped edge, one lit half.
function holly(x, y, length, angle) {
  const w = length * .27;
  const side = (s) => `M0 0Q${n(length * .1)} ${n(s * w * .5)} ${n(length * .16)} ${n(s * w)}Q${n(length * .3)} ${n(s * w * .55)} ${n(length * .46)} ${n(s * w * 1.15)}Q${n(length * .58)} ${n(s * w * .5)} ${n(length * .76)} ${n(s * w * .8)}Q${n(length * .84)} ${n(s * w * .25)} ${length} 0Z`;
  return `<g transform="translate(${n(x)} ${n(y)}) rotate(${angle})"><path d="${side(-1)}" fill="#2c6246"/><path d="${side(1)}" fill="#123a2a"/><path d="M0 0H${n(length * .92)}" stroke="#7ea383" stroke-width=".8"/></g>`;
}

// One swag. The tile repeats, so both ends meet under the same cluster of holly.
const W = 480, SAG = 30, TOP = 5;
const rope = (x) => TOP + SAG * 4 * (x / W) * (1 - x / W);
const strokes = PINE.map(() => '');
for (let x = -14; x < W + 14; x += 1.15) {
  const t = Math.min(W, Math.max(0, x));
  const slope = Math.atan(SAG * 4 * (1 - 2 * t / W) / W);
  for (const side of [-1, 1]) {
    const a = slope + side * range(.35, 1.25);
    const length = range(8, 17);
    const tone = side < 0 ? Math.floor(range(1, 4)) : Math.floor(range(0, 2.6));
    strokes[tone] += `M${n(x)} ${n(rope(t) + range(-2, 2))}l${n(Math.cos(a) * length)} ${n(Math.sin(a) * length)}`;
  }
}
const pine = strokes.map((d, i) => `<path d="${d}" stroke="${PINE[i]}" stroke-width="1.5" stroke-linecap="round" fill="none"/>`).join('');
const cluster = (x, y) => holly(x, y, 34, 152) + holly(x, y, 34, 28) + holly(x, y, 30, 92) + berry(x - 6, y + 2, 5.4) + berry(x + 6, y + 3, 5.4) + berry(x, y + 11, 5.4);
const bulbs = [52, 100, 148, 196, 240, 284, 332, 380, 428].map((x, i) => [x, rope(x) + 9 + (i % 2) * 5]);
const bulb = ([x, y]) => `<circle cx="${x}" cy="${n(y)}" r="11" fill="url(#g)"/><circle cx="${x}" cy="${n(y)}" r="3.6" fill="#ffcd6b"/><circle cx="${x - 1}" cy="${n(y - 1)}" r="1.3" fill="#fff6dd"/>`;
const defs = '<defs><radialGradient id="g"><stop stop-color="#ffbe55" stop-opacity=".5"/><stop offset="1" stop-color="#ffbe55" stop-opacity="0"/></radialGradient></defs>';
const small = [[124, 3], [262, -4], [356, 4]].map(([x, dy]) => berry(x, rope(x) + dy, 4) + berry(x + 8, rope(x) + dy + 3, 4)).join('');
writeFileSync(resolve(out, 'garland.svg'), svg(W, 72, defs + pine + small + bulbs.map(bulb).join('') + cluster(0, 12) + cluster(W, 12)));

// The sprig for one corner of a card.
writeFileSync(resolve(out, 'holly.svg'), svg(96, 72, holly(48, 34, 46, 168) + holly(48, 34, 46, 14) + holly(48, 34, 38, 78) + berry(41, 33, 7) + berry(55, 34, 7) + berry(48, 45, 7)));

// A string of lights for one panel, unlit and lit. Scrolling uncovers the lit one.
const L = 240;
const wire = `<path d="M0 3Q60 33 120 3T240 3" stroke="#0c2b1f" stroke-width="1.6" fill="none"/>`.replace('T240 3', 'Q180 33 240 3');
const spots = [30, 60, 90, 150, 180, 210].map((x) => { const t = (x % 120) / 120; return [x, 3 + 30 * 2 * t * (1 - t) ]; });
const lamp = (fill, glowing) => ([x, y], i) => `${glowing ? `<circle cx="${x}" cy="${n(y + 8)}" r="16" fill="url(#g)"/>` : ''}<path d="M${x - 2.5} ${n(y)}h5v4h-5z" fill="#0c2b1f"/><path d="M${x} ${n(y + 16)}Q${x - 6} ${n(y + 10)} ${x - 3} ${n(y + 4)}h6Q${x + 6} ${n(y + 10)} ${x} ${n(y + 16)}" fill="${fill[i % fill.length]}"/>`;
writeFileSync(resolve(out, 'lights-off.svg'), svg(L, 44, wire + spots.map(lamp(['#8b8467', '#6d4340'], false)).join('')));
writeFileSync(resolve(out, 'lights-on.svg'), svg(L, 44, defs + wire + spots.map(lamp(['#ffcd6b', '#c2303b'], true)).join('')));
