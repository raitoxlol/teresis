// Christmas ornaments, cut on the same 30-60-90 grid as the lotus and the butterfly.
// The page stylesheet shows them only while the Christmas edition is on.
const FACETS = {
  ball: [
    ['#c2303b', 'M30 62 9 74 30 86Z'], ['#a3222e', 'M30 62 51 74 30 86Z'], ['#d4505a', 'M9 74 9 98 30 86Z'],
    ['#8a1a26', 'M51 74 51 98 30 86Z'], ['#a3222e', 'M9 98 30 110 30 86Z'], ['#741320', 'M51 98 30 110 30 86Z'],
  ],
  star: [
    ['#f3cc79', 'M30 54 30 86 21 70Z'], ['#b77f2c', 'M30 54 30 86 39 70Z'], ['#d9af5b', 'M58 70 30 86 39 70Z'], ['#a06c22', 'M58 70 30 86 48 86Z'],
    ['#c98b32', 'M58 102 30 86 48 86Z'], ['#8d5d1b', 'M58 102 30 86 39 102Z'], ['#c98b32', 'M30 118 30 86 39 102Z'], ['#e8b651', 'M30 118 30 86 21 102Z'],
    ['#b77f2c', 'M2 102 30 86 21 102Z'], ['#f3cc79', 'M2 102 30 86 12 86Z'], ['#d9af5b', 'M2 70 30 86 12 86Z'], ['#fae0a4', 'M2 70 30 86 21 70Z'],
  ],
  drop: [
    ['#f8f0dd', 'M30 56 14 74 30 80Z'], ['#d8cbb0', 'M30 56 46 74 30 80Z'], ['#c2303b', 'M14 74 30 80 30 92 14 84Z'],
    ['#8a1a26', 'M46 74 30 80 30 92 46 84Z'], ['#f1e9d6', 'M14 84 30 92 30 126Z'], ['#c4b596', 'M46 84 30 92 30 126Z'],
  ],
} as const;

export function Ornament({kind}: {kind: keyof typeof FACETS}) {
  const top = kind === 'ball' ? 62 : kind === 'star' ? 54 : 56;
  return (
    <svg className={`ornament ornament--${kind}`} viewBox="0 0 60 130" width="60" height="130" aria-hidden="true">
      <path d={`M30 0V${top - 6}`} stroke="#d9af5b" strokeWidth="1.4" />
      <path d={`M26 ${top - 7}h8v8h-8z`} fill="#d9af5b" />
      {FACETS[kind].map(([fill, d]) => <path key={d} fill={fill} stroke={fill} strokeWidth=".6" strokeLinejoin="round" d={d} />)}
    </svg>
  );
}
