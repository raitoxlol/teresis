---
name: Teresis
description: Local memory for AI agents. A botanical engraving and a geometric lotus on warm paper.
colors:
  paper: "#faf8f3"
  surface: "#eeeae2"
  ink: "#241e1b"
  action: "#751d28"
  muted: "#594f48"
  wine: "#46191e"
  tint: "#f5eae5"
  cream: "#faf4e9"
  rose: "#f2baa8"
typography:
  display: { family: "Cormorant, 'Iowan Old Style', Georgia, serif", weight: 400, tracking: "-0.035em" }
  text: { family: "Allo, system-ui, sans-serif", size: "17px", line: 1.55 }
  code: { family: "'Fragment Mono', ui-monospace, monospace" }
radius:
  small: "4px"
  card: "6px"
  panel: "8px"
  button: "4px"
---

# Teresis design

The [website](site/src/App.tsx) sets the visual direction. The lotus appears at two scales. In the
header it is a small geometric mark. In the opening it fills the right side of the page, with the
linework of a botanical engraving. The stem ends at the edge of the paper. On a phone the words
and actions come first, with the flower below.

## Type and colour

- Set headings in regular Cormorant Garamond. Give the opening two lines and room for descenders.
  Use lining figures for dates and measurements. Use the true italic sparingly in longer titles.
- Use Allo for reading and controls and Fragment Mono for commands. The [font files and licences](site/src/fonts/)
  ship with the site.
- Set charcoal ink on warm paper. Reserve burgundy for the print, mark, primary action and current values.
  Use wine for the shared-memory example and charcoal for code and the footer. Use cream on dark ground.
- Use the [existing lotus geometry](brand/logo/) in the [site wordmark](site/src/Shell.tsx). Space
  the capitals by 0.12em on desktop. The mark is also the favicon and the flower in the chart.

## Artwork

The original AI-generated lotus illustration uses fine lines in a single ink. The two
[responsive AVIF files](site/public/art/) are 640 and 1254 pixels square. The print sits on
paper using multiply blending inside its own container. Keep the edges of the petals clear of the headline.
A closer crop introduces the guides. Use the real [Studio screenshots](site/public/studio/)
when showing the product.

The [social preview](site/public/og-card.png) carries the same headline, wordmark and lotus.
To regenerate it from a production build in Boat, run these commands from the site directory.
Supply PLAYWRIGHT and CHROMIUM when they are outside the usual search paths.

```sh
npm ci
npm run build
node scripts/art/card.mjs
npm run build
node scripts/check_home.mjs
```

## Layout and interaction

The [stylesheet](site/src/styles.css) sets a 1280px reading frame. The opening print extends into
the outer margin. Align prose, controls and navigation to the inner edge. Use small corner radii,
fine borders and generous space. Leave dense tables horizontally scrollable with visible headings.

Keep the install action and demo available immediately. Show the same project review moving from
Friday to Saturday in the browser demo and the two-agent example. Make clear which examples stay
in the browser and which commands change a local installation. Show what capture saves before setup.

The [garden](site/src/Garden.tsx) echoes flowers at the end of the page and saves them in the
browser when storage is available. Motion follows an action and respects reduced motion.
Keep instructions, the film transcript, navigation and product information usable without JavaScript.

## Product language

Name Hermes Agent and the MCP clients. Explain the default local store, what the agent may send
to its model, and how a keyed correction retains the earlier value. Keep retrieval metrics separate
from answer accuracy. Cite the run, sample size and limitations. Use the published version in
[site data](site/src/data.ts) until a new release is available.
