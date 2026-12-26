---
name: Teresis
description: A white page and a living meadow. Local long-term memory for Hermes Agent and other AI agents.
colors:
  paper: "#ffffff"
  surface: "#f3f6f1"
  ink: "#0c2b1f"
  action: "#123a2a"
  muted: "#40574a"
  ochre: "#d9af5b"
  ochre-tint: "#fbf4e3"
  ochre-badge: "#f8e9c4"
  ochre-ink: "#6f5112"
  cream: "#f1e9d6"
  sage: "#b8cbb4"
typography:
  display: { family: "Cormorant, 'Iowan Old Style', Georgia, serif", weight: 400, tracking: "-0.018em" }
  text: { family: "Allo, system-ui, sans-serif", size: "17px", line: 1.55 }
  code: { family: "'Fragment Mono', ui-monospace, monospace" }
radius:
  small: "10px"
  card: "16px"
  panel: "24px"
  button: "999px"
shadow:
  card: "0 18px 40px -18px rgba(12, 43, 31, 0.45)"
---

# Teresis design

**This is the look of Teresis.** The website set it, and everything else follows it: docs pages,
README pictures, link previews, slides, posts and any app screen. Reuse the pieces below before
making new ones.

## The idea

A white page, deep green ink, and a meadow that is alive. The interface is crisp and the nature
behind it is soft. Words are plain. Each screen has one thing to look at.

Let people discover that Teresis pays attention. A visitor plants a flower on the first screen
and finds it in the same place at the end. They change how they take their tea and the next
reply gets it right. Give a detail a second appearance only when it shows what Teresis remembers.

## Colour

| Token | Value | Use |
| --- | --- | --- |
| paper | `#ffffff` | The page. The background is white. |
| surface | `#f3f6f1` | Quiet fills: cards, code lines. |
| ink | `#0c2b1f` | Text, the footer, the terminal. |
| action | `#123a2a` | The main button. |
| muted | `#40574a` | Second-level text. |
| ochre | `#d9af5b` | The one accent: gold flowers, the `$` prompt, highlights. |
| ochre-tint, ochre-badge, ochre-ink | `#fbf4e3`, `#f8e9c4`, `#6f5112` | The memory card and its `current` label. |
| cream, sage | `#f1e9d6`, `#b8cbb4` | Text on ink. |

Sky blue, peach and night teal appear only inside the art. They are never text or button colours.

## Type

- **Cormorant Garamond** for headings, regular weight. Pair upright type with its true italic for the word that carries the line.
- **Allo** for everything you read.
- **Fragment Mono** for code, and for the characters the grass is made of.
- **Jost** only inside the logo, which is outlined vector.

Font files and their open licences are in [`site/src/fonts/`](site/src/fonts).

## Logo

The lotus mark and lockups are in [`brand/logo/`](brand/logo); see [`brand/README.md`](brand/README.md).
The same lotus is the gold flower in the meadow.

## Art

All art is painted by code from the same few pieces: bushes, grass blades, white daisies with an
ochre heart, and ochre lotus flowers. Grass is set in text characters, light bleeds warm around
bright things (halation), and a film grain sits over it all. The paint is seeded, so a rebuild gives
the same picture.

| Asset | Where | Use it for |
| --- | --- | --- |
| Living meadow | [`site/src/meadow.ts`](site/src/meadow.ts), [`MeadowArt.tsx`](site/src/MeadowArt.tsx), `site/public/art/meadow-*.webp`, `map-*.webp` | The one big moment: top and bottom of a page. Clouds drift, the grass moves, a click plants a flower. |
| `foreground.webp` | `site/public/art/` | The nearest daisies and lotus flowers, painted from the meadow kit. Keep the centre low for new flowers. |
| `butterfly.svg` | `site/public/art/` | A small ochre butterfly drawn on the lotus grid. It rests beside the headline and visits a newly planted flower. |
| `backdrop-meadow.webp` (2000×900) | `site/public/art/` | Wide panels with several cards. Pale sky. |
| `backdrop-day.webp` (1200×1200) | `site/public/art/` | Behind one card or a code window. |
| `backdrop-dusk.webp` (1200×1200) | `site/public/art/` | The same, warmer. Second card in a row. |
| `backdrop-night.webp` (1200×1200) | `site/public/art/` | The same, dark. A single big number. |
| `still-faq.webp` | `site/public/art/` | A quiet picture beside text. |
| `studio.webp`, `studio-phone.webp` | `site/public/studio/` | The real Studio, cropped from `docs/img/memory-studio.png`. |
| `og-card.png` (1200×630) | `site/public/` | The link preview. |

On a web page, a backdrop fills a panel with `object-fit: cover; object-position: 50% 100%`, so the
flowers stay in view. White cards float over it with the card shadow. Text never sits straight on
grass or flowers.

### Make or change art

From `site/`, with Playwright and a Chromium:

```bash
export PLAYWRIGHT=/path/to/node_modules/playwright CHROMIUM=/usr/bin/chromium
node scripts/art/paint.mjs       # the meadow
node scripts/art/backdrops.mjs   # soft-focus scenes and foreground (or use --foreground alone)
node scripts/art/stills.mjs http://localhost:5173/teresis/  # still crop (needs `npm run dev`)
sh scripts/art/responsive.sh     # smaller panels and portrait demo crop, with ImageMagick 7
node scripts/art/card.mjs        # link preview from the latest `npm run build`
```

A new mood is one entry in `MOODS` in [`site/scripts/art/backdrops.js`](site/scripts/art/backdrops.js)
plus one line in `backdrops.mjs`. A new flower or plant goes in
[`paint.js`](site/scripts/art/paint.js), so the meadow and the backdrops share it.

## Layout and parts

Styles live in [`site/src/styles.css`](site/src/styles.css).

- One 1280px container. Headings start on its left edge; scenes and the closing line are centred.
- Sections are separated by space, not by lines or flat coloured bands. A painted scene can run full width.
- **Panel:** 24px corners, a backdrop inside, cards on top.
- **Card:** white or surface, 16px corners, the card shadow.
- **Buttons:** pills. One main action per screen (`Install Teresis`); the other is outlined.
- **Section opening:** a large heading on the left and one short paragraph on the right (`.head-row`).
- **Rhythm:** sections are as tall as their content. Change the scale from one to the next, and don't
  put the same picture-with-a-card layout in two neighbouring sections.
- **Note as headline:** in the demo the current fact is set in Cormorant at heading size, with the old
  one struck through above it.
- **The word in the landscape:** the first screen sets one word across the page and stands it behind the
  near hills. `front-*.webp` is the painting's near half; the page uses it as a mask. Keep every letter readable.
- **Scene:** a full-width place (`.scene`) with one large centred heading and one object. The object is
  planted: `foreground.webp` or `winter-foreground.webp` grows in front of its base. Day scenes fade in
  from paper. Night and dusk scenes are sheets with round shoulders and white text. Put plain white
  sections between them.
- **Stems:** a chart grows from a ground line at zero. Teresis is the ochre lotus, the others are sage,
  and each has its number. They don't animate.
- **Memory rows:** a fact and a small round label. `current` is ochre; a replaced fact is struck through.
- **Chat bubbles:** the person speaks in ink, the agent in white.
- **Terminal:** ink background, cream text, ochre `$`.
- **Footer:** ink, rising out of the meadow.

## Motion

The meadow moves. Planting a flower brings the butterfly down to it. The closing scene remembers
the same flowers. Their positions stay in this browser between visits when storage is available.
The first word rises from behind the hill and goes down again on scroll. Objects rise into their
scenes, and controls spring when pressed. One headline assembles on scroll. Moving art has a pause button, stops off screen and draws a
single still frame when the visitor asks for reduced motion. Without WebGL the painting shows
as a picture.

## Words

- Short, plain sentences that someone new can read.
- Hermes Agent comes first. Claude Code, Codex, Cursor and MCP clients are "also works with".
- Say only what the code does today. Check a behaviour before claiming it.
- A heading names its thing.

## Don't

- Don't bring back the older dark page or its construction-grid background.
- Don't copy another product's artwork or use stock pictures. Paint it with the pieces above.
- Don't add a second accent colour, outlined glows or decorative gradients.
