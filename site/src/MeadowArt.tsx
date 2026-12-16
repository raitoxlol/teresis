// The meadow as a layer behind a section: one canvas that shows the painting (its CSS background)
// until the living ASCII version draws over it.
import {useEffect, useRef, useState} from 'react';
import {mountMeadow, type Meadow} from './meadow';
import {BASE} from './Shell';

const art = (file: string) => `${BASE}art/${file}.webp`;

// An upright screen needs the taller painting. The closing box is short on a tablet, so only phones.
const TALL = {hero: '(max-width: 639px), (max-width: 1100px) and (orientation: portrait)', close: '(max-width: 639px)'};

// Bow out beside the headline, cross low over the grass, then settle on the flower.
// Sample once per trip so the browser can animate the transforms without a frame loop.
function flightPath(start: DOMMatrixReadOnly, dx: number, dy: number, arc: number): Keyframe[] {
  const side = Math.sign(arc) || 1;
  const startAngle = Math.atan2(start.b, start.a) * 180 / Math.PI;
  const startScale = Math.hypot(start.a, start.b);
  function leg(returning: boolean) {
    return Array.from({length: 33}, (_, i) => {
      const progress = i / 32;
      const t = (1 - Math.cos(Math.PI * (returning ? 1 - progress : progress))) / 2;
      const u = 1 - t;
      const bend = returning ? arc * .56 : arc;
      const x = (returning ? 0 : start.e * u) + bend * 3 * u * t + dx * t ** 3;
      const y = (returning ? 0 : start.f * u ** 3) + dy * (1 - u ** 2);
      const angle = (returning ? 18 : startAngle) * u - 14 * side * t
        + side * (returning ? -23 : 23) * Math.sin(2 * Math.PI * t);
      const size = (returning ? 1 : startScale) * u + .63 * t;
      return {
        offset: returning ? .63 + .37 * progress : .4 * progress,
        transform: `translate(${x}px, ${y}px) rotate(${angle}deg) scale(${size})`,
      };
    });
  }
  // Identical poses at 40% and 63% leave a second to rest.
  return [...leg(false), ...leg(true)];
}

export function useMeadow(sky: 'hero' | 'close') {
  const canvas = useRef<HTMLCanvasElement>(null);
  const meadow = useRef<Meadow | null>(null);
  const butterfly = useRef<HTMLSpanElement>(null);
  const [count, setCount] = useState(0);
  const [ready, setReady] = useState(false);
  const [planted, setPlanted] = useState(false);
  const [visible, setVisible] = useState(false);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    const node = canvas.current!;
    const visibility = new IntersectionObserver(([entry]) => {
      setVisible(entry.isIntersecting);
      if (!entry.isIntersecting) cancelFlight();
    });
    if (sky === 'hero') visibility.observe(node);
    let gone = false;
    let notice: number;
    let welcome: number;
    const insect = butterfly.current;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    let flight: Animation | undefined;

    function cancelFlight() {
      flight?.cancel();
    }
    function visit(x: number, y: number) {
      if (!insect?.animate || reduced.matches || document.hidden ||
          !insect.parentElement?.hasAttribute('data-moving')) return;
      const field = node.getBoundingClientRect();
      if (field.top + y > window.innerHeight || field.top + y < 0) return;

      // A second click redirects the butterfly from its current pose.
      const start = new DOMMatrixReadOnly(getComputedStyle(insect).transform);
      cancelFlight();
      insect.dataset.flying = 'true';
      const home = insect.getBoundingClientRect();
      const dx = field.left + x - home.left - home.width / 2;
      const dy = field.top + y - home.top - home.height / 2 - insect.offsetHeight * .21;
      const side = home.left + home.width / 2 < field.left + field.width / 2 ? -1 : 1;
      const edge = side > 0 ? field.right - home.right : field.left - home.left;
      const arc = Math.sign(edge) * Math.min(Math.abs(edge) * .7, 125);
      const trip = insect.animate(flightPath(start, dx, dy, arc), {duration: 4600});
      flight = trip;
      trip.onfinish = trip.oncancel = () => {
        if (flight !== trip) return;
        flight = undefined;
        delete insect.dataset.flying;
      };
    }
    function onPlant(x: number, y: number) {
      window.clearTimeout(welcome);
      setPlanted(true);
      window.clearTimeout(notice);
      notice = window.setTimeout(() => setPlanted(false), 2400);
      visit(x, y);
    }
    if (insect) {
      reduced.addEventListener('change', cancelFlight);
      window.addEventListener('resize', cancelFlight);
      document.addEventListener('visibilitychange', cancelFlight);
    }
    const phone = window.matchMedia('(max-width: 639px)').matches;
    const tall = window.matchMedia(TALL[sky]).matches;
    const name = tall ? 'tall' : 'wide';
    // mount only when the section is near, so the page below costs nothing on arrival
    const watcher = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return;
      watcher.disconnect();
      mountMeadow(node, {
        art: art(`meadow-${name}`), map: art(`map-${name}`),
        ratio: tall ? 1100 / 900 : 2400 / 900,
        reach: phone ? .49 : tall || sky === 'close' ? .66 : .54,
        sky, onPlant, onCount: setCount,
      })
        .then((mounted) => {
          if (!mounted) return;
          if (gone) return mounted.destroy();
          meadow.current = mounted;
          setReady(true);
          // Look up the position after the entrance, without planting or announcing a new flower.
          if (insect && !reduced.matches) {
            welcome = window.setTimeout(() => {
              const flower = mounted.lastFlower();
              if (flower) visit(flower.x, flower.y);
            }, 1600);
          }
        })
        .catch((error) => console.warn('Teresis meadow stayed still', error));
    }, {rootMargin: '40% 0px'});
    watcher.observe(node);
    return () => {
      gone = true;
      visibility.disconnect();
      cancelFlight();
      window.clearTimeout(welcome);
      window.clearTimeout(notice);
      reduced.removeEventListener('change', cancelFlight);
      window.removeEventListener('resize', cancelFlight);
      document.removeEventListener('visibilitychange', cancelFlight);
      watcher.disconnect();
      meadow.current?.destroy();
    };
  }, [sky]);

  function toggle() {
    butterfly.current?.getAnimations?.().forEach((flight) => paused ? flight.play() : flight.pause());
    meadow.current?.setPaused(!paused);
    setPaused(!paused);
  }

  return {
    count,
    butterfly: (
      <span className="butterfly-path" data-moving={ready && visible && !paused || undefined} aria-hidden="true">
        <span className="butterfly" ref={butterfly} />
      </span>
    ),
    layer: <canvas className={`meadow meadow--${sky}`} ref={canvas} aria-hidden="true" />,
    plant: ready && (
      <button className="meadow-plant" type="button" onClick={() => meadow.current?.plant()}>
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
          <path d="M12 8C10 0 2 5 8 10c-9-2-7 8 1 4-6 7 4 10 4 2 5 7 11-1 3-4 9-3 1-11-2-4 1-8-7-7-2 0Z" />
          <circle cx="12" cy="12" r="2.5" />
        </svg>
        <span aria-live="polite">{planted ? 'Flower planted' : count ? 'Plant another' : 'Plant a flower'}</span>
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
