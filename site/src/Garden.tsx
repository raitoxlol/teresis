import {useEffect, useState} from 'react';
import {PETALS} from './lotus';

// The old landscape saved normalized coordinates. Keep visitors' flowers across the redesign.
const key = 'teresis.flowers.v1';
const limit = 24;
type Flower = [number, number];

export function useGarden() {
  const [flowers, setFlowers] = useState<Flower[]>([]);
  useEffect(() => {
    try {
      const saved = JSON.parse(localStorage.getItem(key) ?? '[]');
      if (Array.isArray(saved)) {
        setFlowers(saved.filter((pair) => Array.isArray(pair) && pair.length === 2 &&
          pair.every(n => Number.isFinite(n) && n >= 0 && n <= 1)).slice(-limit));
      }
    } catch { /* The page also works without storage. */ }
  }, []);

  function plant() {
    const flower: Flower = [Math.random(), Math.random()];
    const next = [...flowers, flower].slice(-limit);
    setFlowers(next);
    try { localStorage.setItem(key, JSON.stringify(next)); } catch { /* In memory only. */ }
  }

  return {flowers, plant};
}

export function Garden({flowers, plant}: {flowers: Flower[]; plant?: () => void}) {
  return (
    <div className="garden">
      {plant && (
        <button className="plant" type="button" onClick={plant}>
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true" stroke="currentColor"><path d="M1 8h14M8 1v14" /></svg>
          {flowers.length ? 'Plant another' : 'Plant a flower'}
        </button>
      )}
      <div className="garden__row" aria-hidden="true">
        {flowers.map(([x, y]) => (
          <svg key={x} viewBox="0 0 156 136" width="18" height="16" fill="currentColor"
            style={{transform: `rotate(${x * 30 - 15}deg) scale(${.78 + y * .4})`}}>
            <path d={PETALS.join('')} />
          </svg>
        ))}
      </div>
      {plant && <span className="sr-only" role="status">{flowers.length > 0 && `${flowers.length} planted. Find your flowers at the end of the page.`}</span>}
    </div>
  );
}
