// The browser can show the painting before the living ASCII version draws over it.
import {useEffect, useRef, useState} from 'react';
import {mountMeadow, type Meadow} from './meadow';
import {BASE} from './Shell';

const art = (file: string) => `${BASE}art/${file}.webp`;
const PHONE = '(max-width: 639px)';
const PORTRAIT = '(max-width: 1100px) and (orientation: portrait)';

export function useMeadow(sky: 'hero' | 'close', winter: boolean) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const meadow = useRef<Meadow | null>(null);
  const butterfly = useRef<HTMLSpanElement>(null);
  const [count, setCount] = useState(0);
  const [ready, setReady] = useState(false);
  const [planted, setPlanted] = useState(false);
  const [paused, setPaused] = useState(false);
  const pausedRef = useRef(false);
  const [crop, setCrop] = useState<'phone' | 'portrait' | 'wide'>();
  const night = winter && sky === 'close';
  const prefix = night ? 'eve-' : winter ? 'snow-' : '';
  const painting = winter ? `winter-${prefix}` : 'meadow-';
  const layer = `meadow meadow--${sky === 'hero' ? 'open' : sky}`;

  // Keep the canvas and the CSS mask on the same painting after a rotation.
  useEffect(() => {
    const phone = window.matchMedia(PHONE);
    const portrait = window.matchMedia(PORTRAIT);
    const fit = () => setCrop(phone.matches ? 'phone' : sky === 'hero' && portrait.matches ? 'portrait' : 'wide');
    fit();
    phone.addEventListener('change', fit);
    portrait.addEventListener('change', fit);
    return () => {
      phone.removeEventListener('change', fit);
      portrait.removeEventListener('change', fit);
    };
  }, [sky]);

  useEffect(() => {
    if (!crop) return;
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
    const phone = crop === 'phone';
    const tall = crop !== 'wide';
    const size = tall ? 'tall' : 'wide';
    // mount only when the section is near, so the page below costs nothing on arrival
    const watcher = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      watcher.disconnect();
      mountMeadow(node, {
        winter, night, art: art(painting + size), map: art(`map-${prefix}${size}`),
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
  }, [sky, winter, crop, night, painting, prefix]);

  function toggle() {
    butterfly.current?.getAnimations?.().forEach((flight) => flight.cancel());
    meadow.current?.setPaused(!paused);
    pausedRef.current = !paused;
    setPaused(!paused);
  }

  return {
    count,
    butterfly: <span className="butterfly" ref={butterfly} data-active={!paused || undefined} data-flying={planted && !paused || undefined} aria-hidden="true" />,
    layer: <>
      <picture className={layer} data-winter={winter || undefined} aria-hidden="true">
        <source media={sky === 'hero' ? `${PHONE}, ${PORTRAIT}` : PHONE} srcSet={art(painting + 'tall')} width="1100" height="900" />
        <img alt="" src={art(painting + 'wide')} width="2400" height="900"
          loading={sky === 'hero' ? 'eager' : 'lazy'} fetchPriority={sky === 'hero' ? 'high' : 'auto'} />
      </picture>
      <canvas key={`${winter}-${crop}`} className={layer} ref={canvas} aria-hidden="true" />
    </>,
    plant: ready && (
      <button className="meadow-plant" type="button" onClick={event => meadow.current?.plant(event.currentTarget.getBoundingClientRect().top)}>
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
