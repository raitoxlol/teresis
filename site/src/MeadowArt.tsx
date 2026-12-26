// The meadow as a layer behind a section: one canvas that shows the painting (its CSS background)
// until the living ASCII version draws over it.
import {useEffect, useRef, useState} from 'react';
import {mountMeadow, type Meadow} from './meadow';
import {BASE} from './Shell';

const art = (file: string) => `${BASE}art/${file}.webp`;

// An upright screen needs the taller painting. The closing box is short on a tablet, so only phones.
const TALL = {hero: '(max-width: 639px), (max-width: 1100px) and (orientation: portrait)', close: '(max-width: 639px)'};

export function useMeadow(sky: 'hero' | 'close', winter: boolean) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const meadow = useRef<Meadow | null>(null);
  const butterfly = useRef<HTMLSpanElement>(null);
  const [count, setCount] = useState(0);
  const [ready, setReady] = useState(false);
  const [planted, setPlanted] = useState(false);
  const [paused, setPaused] = useState(false);
  const pausedRef = useRef(false);

  useEffect(() => {
    const node = canvas.current!;
    setReady(false);
    setPlanted(false);
    let gone = false;
    let timer: number;
    function onPlant(x: number, y: number) {
      setPlanted(true);
      window.clearTimeout(timer);
      timer = window.setTimeout(() => setPlanted(false), 2400);

      const insect = butterfly.current;
      if (!insect?.animate || !insect.dataset.active || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      insect.getAnimations().forEach((flight) => flight.cancel());
      const origin = insect.getBoundingClientRect();
      const field = node.getBoundingClientRect();
      const dx = field.left + x - origin.left - origin.width / 2;
      const dy = field.top + y - origin.top - origin.height * .75;
      const arc = Math.min(120, field.width * .08);
      const landing = `translate(${dx}px, ${dy}px) rotate(-26deg) scale(.68)`;
      insect.animate([
        {transform: 'rotate(29deg)'},
        {transform: `translate(${dx * .15 + arc}px, ${dy * .57}px) rotate(150deg)`, offset: .2},
        {transform: landing, offset: .42},
        {transform: landing, offset: .60},
        {transform: `translate(${dx * .55 - arc}px, ${dy * .38}px) rotate(-10deg)`, offset: .8},
        {transform: 'rotate(29deg)'},
      ], {duration: 2400, easing: 'ease-in-out'});
    }
    const phone = window.matchMedia('(max-width: 639px)').matches;
    const tall = window.matchMedia(TALL[sky]).matches;
    const night = winter && sky === 'close';
    const name = `${night ? 'eve-' : winter ? 'snow-' : ''}${tall ? 'tall' : 'wide'}`;
    // mount only when the section is near, so the page below costs nothing on arrival
    const watcher = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      watcher.disconnect();
      mountMeadow(node, {
        winter, night, art: art(`${winter ? 'winter' : 'meadow'}-${name}`), map: art(`map-${name}`),
        ratio: tall ? 1100 / 900 : 2400 / 900,
        reach: sky === 'close' ? (phone ? .49 : .66) : phone ? .62 : tall ? .66 : .6,
        sky, onPlant, onCount: setCount,
      })
        .then((mounted) => {
          if (!mounted) return;
          if (gone) return mounted.destroy();
          meadow.current = mounted;
          mounted.setPaused(pausedRef.current);
          setReady(true);
        })
        .catch((error) => console.warn('Teresis meadow stayed still', error));
    }, {rootMargin: '40% 0px'});
    watcher.observe(node);
    return () => {
      gone = true;
      window.clearTimeout(timer);
      watcher.disconnect();
      meadow.current?.destroy();
      meadow.current = null;
    };
  }, [sky, winter]);

  function toggle() {
    butterfly.current?.getAnimations?.().forEach((flight) => flight.cancel());
    meadow.current?.setPaused(!paused);
    pausedRef.current = !paused;
    setPaused(!paused);
  }

  return {
    count,
    butterfly: <span className="butterfly" ref={butterfly} data-active={!paused || undefined} data-flying={planted && !paused || undefined} aria-hidden="true" />,
    layer: <canvas key={String(winter)} className={`meadow meadow--${sky === 'hero' ? 'open' : sky}`} data-winter={winter || undefined} ref={canvas} aria-hidden="true" />,
    plant: ready && (
      <button className="meadow-plant" type="button" onClick={() => meadow.current?.plant()}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          {winter ? <path d="M12 1Q13 11 22 12Q13 13 12 23Q11 13 2 12Q11 11 12 1Z" fill="currentColor" /> : <>
            <path d="M12 8C10 0 2 5 8 10c-9-2-7 8 1 4-6 7 4 10 4 2 5 7 11-1 3-4 9-3 1-11-2-4 1-8-7-7-2 0Z" />
            <circle cx="12" cy="12" r="2.5" />
          </>}
        </svg>
        <span aria-live="polite">{winter
          ? planted ? 'Star lit' : count ? 'Light another' : 'Light a star'
          : planted ? 'Flower planted' : count ? 'Plant another' : 'Plant a flower'}</span>
      </button>
    ),
    pause: ready && (
      <button className="meadow-pause" type="button" onClick={toggle} aria-label={paused ? 'Play the meadow' : 'Pause the meadow'}>
        <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
          {paused ? <path d="M3 2l9 5-9 5z" fill="currentColor" /> : <path d="M3 2h3v10H3zM8 2h3v10H8z" fill="currentColor" />}
        </svg>
      </button>
    ),
  };
}
