// The meadow as a layer behind a section: one canvas that shows the painting (its CSS background)
// until the living ASCII version draws over it.
import {useEffect, useRef, useState} from 'react';
import {mountMeadow, type Meadow} from './meadow';
import {BASE} from './Shell';

const art = (file: string) => `${BASE}art/${file}.webp`;

// An upright screen needs the taller painting. The closing box is short on a tablet, so only phones.
const TALL = {hero: '(max-width: 639px), (max-width: 1100px) and (orientation: portrait)', close: '(max-width: 639px)'};

export function useMeadow(sky: 'hero' | 'close') {
  const canvas = useRef<HTMLCanvasElement>(null);
  const meadow = useRef<Meadow | null>(null);
  const [moves, setMoves] = useState(false);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const node = canvas.current!;
    let gone = false;
    const phone = window.matchMedia('(max-width: 639px)').matches;
    const tall = window.matchMedia(TALL[sky]).matches;
    const name = tall ? 'tall' : 'wide';
    // mount only when the section is near, so the page below costs nothing on arrival
    const watcher = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      watcher.disconnect();
      mountMeadow(node, {art: art(`meadow-${name}`), map: art(`map-${name}`), ratio: tall ? 1100 / 900 : 2400 / 900, reach: phone ? .5 : .66, sky})
        .then((mounted) => {
          if (!mounted) return;
          if (gone) return mounted.destroy();
          meadow.current = mounted;
          setMoves(!window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        })
        .catch((error) => console.warn('Teresis meadow stayed still', error));
    }, {rootMargin: '40% 0px'});
    watcher.observe(node);
    return () => {
      gone = true;
      watcher.disconnect();
      meadow.current?.destroy();
    };
  }, [sky]);

  function toggle() {
    meadow.current?.setPaused(!paused);
    setPaused(!paused);
  }

  return {
    layer: <canvas className={`meadow meadow--${sky}`} ref={canvas} aria-hidden="true" />,
    pause: moves && (
      <button className="meadow-pause" type="button" onClick={toggle} aria-label={paused ? 'Play the meadow' : 'Pause the meadow'}>
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          {paused ? <path d="M3 2l9 5-9 5z" fill="currentColor" /> : <path d="M3 2h3v10H3zM8 2h3v10H8z" fill="currentColor" />}
        </svg>
      </button>
    ),
  };
}
