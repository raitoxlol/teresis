---
name: Teresis
description: Local long-term memory for AI agents, drawn as a recall trace where violet writes and cyan reads.
colors:
  cyan: "#3be8ff"
  cyan-hover: "#8ff3ff"
  cyan-ink: "#03121b"
  cyan-dim: "rgba(59, 232, 255, 0.13)"
  cyan-field-ink: "#0d3a48"
  violet: "#9b7bff"
  violet-2: "#c6b6ff"
  violet-dim: "rgba(155, 123, 255, 0.16)"
  field: "#160e46"
  field-ink: "#d6ccff"
  field-line: "rgba(198, 182, 255, 0.22)"
  bg: "#060a1c"
  bg-2: "#0a1029"
  bg-3: "#0f1838"
  term-bg: "#050817"
  footer-bg: "#040716"
  line: "rgba(133, 153, 255, 0.16)"
  line-2: "rgba(133, 153, 255, 0.3)"
  ink: "#eef1ff"
  ink-2: "#b4bde3"
  ink-3: "#8f98c2"
  slate: "#59628c"
  error: "#ff9fb0"
typography:
  display:
    fontFamily: "'Clash Grotesk', 'Switzer', system-ui, sans-serif"
    fontSize: "clamp(44px, 5.7vw, 86px)"
    fontWeight: 600
    lineHeight: 0.93
    letterSpacing: "-0.035em"
  headline:
    fontFamily: "'Clash Grotesk', 'Switzer', system-ui, sans-serif"
    fontSize: "clamp(34px, 4.2vw, 62px)"
    fontWeight: 600
    lineHeight: 0.98
    letterSpacing: "-0.032em"
  title:
    fontFamily: "'Clash Grotesk', 'Switzer', system-ui, sans-serif"
    fontSize: "clamp(26px, 2.6vw, 36px)"
    fontWeight: 600
    lineHeight: 1.05
    letterSpacing: "-0.03em"
  numeral:
    fontFamily: "'Clash Grotesk', 'Switzer', system-ui, sans-serif"
    fontSize: "clamp(44px, 4.4vw, 64px)"
    fontWeight: 600
    lineHeight: 0.9
    letterSpacing: "-0.04em"
    fontFeature: "tnum, lnum"
  heading:
    fontFamily: "'Switzer', system-ui, -apple-system, 'Segoe UI', sans-serif"
    fontSize: "19px"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.01em"
  body:
    fontFamily: "'Switzer', system-ui, -apple-system, 'Segoe UI', sans-serif"
    fontSize: "17px"
    fontWeight: 400
    lineHeight: 1.55
    fontFeature: "ss01"
  body-large:
    fontFamily: "'Switzer', system-ui, -apple-system, 'Segoe UI', sans-serif"
    fontSize: "clamp(17px, 1.35vw, 19px)"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "ss01"
  button:
    fontFamily: "'Switzer', system-ui, -apple-system, 'Segoe UI', sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1
    letterSpacing: "-0.005em"
  label:
    fontFamily: "'Switzer', system-ui, -apple-system, 'Segoe UI', sans-serif"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: 1
    letterSpacing: "0.02em"
  wordmark:
    fontFamily: "'Clash Grotesk', 'Switzer', system-ui, sans-serif"
    fontSize: "22px"
    fontWeight: 600
    lineHeight: 1
    letterSpacing: "-0.03em"
  mono:
    fontFamily: "'Fragment Mono', ui-monospace, 'SF Mono', Menlo, monospace"
    fontSize: "12.5px"
    fontWeight: 400
    lineHeight: 1.55
rounded:
  sm: "4px"
  md: "8px"
  lg: "12px"
spacing:
  tight: "8px"
  gap: "12px"
  pane: "14px"
  panel: "20px"
  gutter: "clamp(16px, 4vw, 56px)"
  section: "clamp(72px, 9vw, 128px)"
  wrap: "1280px"
components:
  button-primary:
    backgroundColor: "{colors.cyan}"
    textColor: "{colors.cyan-ink}"
    typography: "{typography.button}"
    rounded: "{rounded.sm}"
    padding: "0 22px"
    height: "48px"
  button-primary-hover:
    backgroundColor: "{colors.cyan-hover}"
    textColor: "{colors.cyan-ink}"
  button-primary-small:
    backgroundColor: "{colors.cyan}"
    textColor: "{colors.cyan-ink}"
    rounded: "{rounded.sm}"
    padding: "0 16px"
    height: "40px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.sm}"
    padding: "0 22px"
    height: "48px"
  button-ghost-hover:
    textColor: "{colors.cyan}"
  copy-button:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "0 12px"
    height: "36px"
  copy-button-done:
    backgroundColor: "{colors.cyan-dim}"
    textColor: "{colors.cyan}"
  command-field:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.ink}"
    typography: "{typography.mono}"
    rounded: "{rounded.md}"
    padding: "8px 8px 8px 16px"
    height: "56px"
  nav-link:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.sm}"
    padding: "0 12px"
    height: "44px"
  nav-link-active:
    textColor: "{colors.ink}"
  input:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "0 14px"
    height: "48px"
  stage:
    backgroundColor: "{colors.bg-3}"
    rounded: "{rounded.lg}"
    padding: "18px"
  pane:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "14px"
  call-write:
    backgroundColor: "{colors.violet-dim}"
    textColor: "{colors.violet-2}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
  call-read:
    backgroundColor: "{colors.cyan-dim}"
    textColor: "{colors.cyan}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
  row:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    padding: "10px 12px"
  row-superseded:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.ink-3}"
  panel:
    backgroundColor: "{colors.bg-2}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "20px"
  segment-pressed:
    backgroundColor: "{colors.cyan-dim}"
    textColor: "{colors.cyan}"
    typography: "{typography.mono}"
    rounded: "{rounded.sm}"
    height: "36px"
  tab-selected:
    backgroundColor: "{colors.bg-3}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    height: "42px"
  section-field:
    backgroundColor: "{colors.field}"
    textColor: "{colors.ink}"
  section-cyan:
    backgroundColor: "{colors.cyan}"
    textColor: "{colors.cyan-ink}"
---

# Design System: Teresis

## Overview

**Creative North Star: "The Recall Trace"**

Every Teresis surface is a trace of one fact travelling between agents. It is written in one session, lands as a row in a single file, and is read back in another session days later. Colour encodes the direction of travel: violet is the write path, cyan is the read path. The page tells that story in the order it happens. First the replay of the two sessions, then the numbered write path, the rows themselves, the clients it plugs into, the LongMemEval evidence and the install command.

The ground is night navy, lit from inside. Raised navy panels sit on it with blue-tinted hairlines. Violet and cyan are light sources, not paint: they glow along the beams, tint the tool calls and bloom faintly behind the hero, violet from the write side (left) and cyan from the read side (right). Headlines are Clash Grotesk set tight and heavy. The interface is Switzer. Fragment Mono appears only where the reader is looking at machine text: sessions, rows, keys, ids and commands. Density is moderate and technical, closer to a well-made developer tool than to a marketing page.

The system rejects the category default of a headline beside a terminal screenshot over a row of feature cards. The proof is shown working, not described.

**Key Characteristics:**
- Violet means write (`memory_remember`), cyan means read (`memory_recall`), the current value and the one filled action.
- Superseded values stay visible: dimmed to cool grey with a 1px strike, never deleted.
- Night-navy ground with three tonal panel layers and blue-tinted 1px hairlines.
- Two drenched fields only: violet for the write path (and the comparison matrix), cyan for install.
- Crisp small corners (4px controls, 8px panels, 12px stages), no drop shadows on panels, glow only from the two path colours.
- The lotus mark carries the same code: cyan centre petal, violet pairs.

## Colors

A night-navy ground lit by two path colours: electric cyan for reading and the present tense, soft violet for writing.

### Primary
- **Recall Cyan** (`cyan`): the read path. `memory_recall` calls, the recall beam, the current row, the Teresis bar in every benchmark chart, the highlighted words in headlines ("AI agents"), focus rings, active nav and tab underlines, and the one filled action button. Text on cyan is Abyss Ink.
- **Bright Recall** (`cyan-hover`): hover state of the filled cyan button only.
- **Abyss Ink** (`cyan-ink`): text and focus outlines on any cyan fill, including the whole install field.
- **Recall Tint** (`cyan-dim`): translucent cyan wash behind read-call headers, pressed segments, the current step, the copied state and the input focus ring.
- **Deep Teal Ink** (`cyan-field-ink`): secondary text, spec labels and rules inside the cyan install field.

### Secondary
- **Write Violet** (`violet`): the write path. The write beam and its glow, the write-path step bars, the outer lotus petals, text selection, and one of the two bloom lights behind the hero and footer.
- **Pale Violet** (`violet-2`): violet as text. `memory_remember` in prose and call headers, write-path numerals, the `$` prompt before a command, the mid lotus petals and the "native" label on the Hermes card.
- **Write Tint** (`violet-dim`): translucent violet wash behind write-call headers.
- **Violet Field** (`field`): the drenched write-path section and the comparison matrix section.
- **Field Lavender** (`field-ink`): body and lead text on the violet field.
- **Field Rule** (`field-line`): hairlines and step dividers on the violet field.

### Neutral
- **Night Navy** (`bg`): the page ground, pane interiors and the dark terminal on the cyan field.
- **Raised Navy** (`bg-2`): panels, rows, cards, inputs, tables and the menu dropdown.
- **Lifted Navy** (`bg-3`): the selected tab, dropdown hover and the top of the stage gradient.
- **Terminal Black** (`term-bg`): the guided-run terminal pane, one step darker than the ground.
- **Footer Black** (`footer-bg`): the footer ground, darkest of all.
- **Blue Hairline** (`line`): every default 1px rule and panel border.
- **Strong Hairline** (`line-2`): emphasised borders (stage, file pane, ghost buttons, inputs) and the resting beam track.
- **Moon White** (`ink`): primary text and headlines.
- **Mist** (`ink-2`): secondary text, leads and nav links.
- **Dusk** (`ink-3`): tertiary text, meta, table headers and superseded values.
- **Slate** (`slate`): non-Teresis benchmark bars and the strike through superseded table rows.
- **Soft Coral** (`error`): field error border and message only.

### Named Rules
**The Direction Rule.** Violet is the write path and cyan is the read path. A tool call, beam, step or label that writes is violet; one that reads, or shows the value that is current now, is cyan. Never swap them, and never use either as plain decoration where it could be read as a direction.

**The One Filled Action Rule.** Solid cyan fill with Abyss Ink text belongs to the primary action ("Install Teresis") and the skip link. Every other control is a hairline outline or a translucent tint.

**The Two Fields Rule.** Only two sections are drenched: the violet field (write path, comparison matrix) and the cyan field (install). Everything else sits on night navy, separated by hairlines.

**The Kept History Rule.** A superseded value is never hidden. It drops to Dusk with a 1px strike (Slate in tables) and keeps its row.

## Typography

**Display Font:** Clash Grotesk (with Switzer, system-ui)
**Body Font:** Switzer (with system-ui, -apple-system, Segoe UI)
**Label/Mono Font:** Fragment Mono (with ui-monospace, SF Mono, Menlo)

**Character:** A tight, heavy grotesk for statements, a clean neutral grotesk for reading, and a narrow mono reserved for the machine. Clash Grotesk and Switzer are Fontshare faces (ITF Free Font License) fetched at build time and self-hosted, never committed; Fragment Mono (OFL) ships with the site.

### Hierarchy
- **Display** (Clash Grotesk 600, clamp(44px, 5.7vw, 86px), line-height 0.93, −0.035em): the hero h1 and the closing line. Highlighted words take Recall Cyan.
- **Headline** (Clash Grotesk 600, clamp(34px, 4.2vw, 62px), 0.98, −0.032em): section h2, balanced, capped around 16ch.
- **Title** (Clash Grotesk 600, clamp(26px, 2.6vw, 36px), 1.05, −0.03em): sub-section heads inside a section (scopes, more benchmarks) and, smaller, comparison panel heads and benchmark totals.
- **Numeral** (Clash Grotesk 600, clamp(44px, 4.4vw, 64px), 0.9, −0.04em, tabular lining figures): write-path step numbers in Pale Violet; the final recall step in Recall Cyan.
- **Heading** (Switzer 600, 19px, 1.3, −0.01em): h3 on cards, panels and steps (17–18px in dense panels).
- **Body** (Switzer 400, 17px, 1.55, ss01): running text. Leads run clamp(17px, 1.35vw, 19px) at 1.5, capped at 52ch; long answers cap near 62–70ch.
- **Button** (Switzer 600, 16px, line-height 1, −0.005em): buttons; 15px on small buttons and nav links.
- **Label** (Switzer 600, 11.5–12.5px, +0.02em, sentence case): tool-call tags ("write", "read"), speaker names in sessions, row states ("current", "superseded"), beam labels and table headers.
- **Mono** (Fragment Mono 400, 12–13.5px, 1.55–1.75): commands, tool calls and arguments, memory ids, keys, scope paths, rows, metric names and figures in data.
- **Wordmark** (Clash Grotesk 600, 22px, −0.03em): "Teresis" beside the mark; a stand-in until the custom grid wordmark is drawn.

### Named Rules
**The Machine Text Rule.** Fragment Mono is for text a machine wrote or will read: ids, keys, commands, rows, paths and data figures. Prose, headings and labels are never mono.

**The Tight Display Rule.** Clash Grotesk is always 600 with negative tracking (−0.03em to −0.04em) and line-height under 1.1. It never sets body text.

## Layout

A centred column, max 1280px plus a fluid gutter of clamp(16px, 4vw, 56px). Sections are full-bleed bands separated by a single 1px top hairline, with vertical padding of clamp(72px, 9vw, 128px). Most sections open with a two-column head (headline 7fr, lead 5fr, bottom-aligned) that stacks below 860px.

- **First viewport:** h1 on the left (about 1.08fr); on the right the lead, the pipx command field with Copy, the cyan Install button, a "See the benchmarks" link and a dotted row of facts. Below them, a full-width stage holds three panes joined by beams: Session 1 (Claude Code, `memory_remember`, violet), `memory.db` (narrower, 0.86fr) and Session 2 (Codex, `memory_recall`, cyan). The hero stacks to one column below 980px.
- **Stage grid:** pane, 56px beam, file pane, 56px beam, pane, with 18px padding. Below 980px the panes stack and the beams turn vertical (52px tall). Below 560px the stage bleeds to 8px from the screen edge.
- **Write path:** five equal columns on the violet field divided by Field Rule hairlines; two columns below 1100px (the last step spans both), one below 600px with the numeral in a 64px left column.
- **Rows:** terminal and table side by side (1fr / 1.08fr) in one 12px-cornered frame, stacking below 980px, with a five-up step selector beneath.
- **Clients:** four cards, two below 1100px, one below 520px; interface panels in two columns below them.
- **Benchmarks:** copy (5fr, sticky at 96px) beside the board (7fr); stacks below 980px.
- **Install:** copy 4fr, terminal 8fr on the cyan field; stacks below 980px.
- **Rhythm:** gaps cluster at 8, 12, 14, 18 and 22px; panels pad 14px (panes), 20px (cards, panels) or 24–26px (comparison panels). Every interactive target is at least 36px tall, and 44–48px for nav, links and buttons.

## Elevation & Depth

Depth is tonal and lit, not cast. Three navy layers (Night Navy, Raised Navy, Lifted Navy) separated by Blue Hairlines do the structural work; panels never cast shadows on the navy ground. Light comes only from the two path colours: the beams glow, the stage carries a faint cyan and violet aura, the Teresis benchmark bar glows cyan, and soft radial blooms sit behind the hero and footer (violet left, cyan right). Two neutral shadows exist for lift where a surface leaves its plane: the menu dropdown, and the dark terminal resting on the cyan install field.

### Shadow Vocabulary
- **Beam glow** (`box-shadow: 0 0 14px var(--violet)` / `0 0 14px var(--cyan)`): the travelling fill of the write and recall beams.
- **Stage aura** (`box-shadow: 0 40px 120px -40px rgba(59, 232, 255, .18), 0 30px 80px -50px rgba(155, 123, 255, .45)`): the hero stage only.
- **Bar glow** (`box-shadow: 0 0 12px rgba(59, 232, 255, .5)`): the Teresis bar in a benchmark chart.
- **Memory-id ring** (`box-shadow: 0 0 0 3px rgba(59, 232, 255, .25)`): a lit memory id.
- **Recall flash** (`0 0 0 4px rgba(59, 232, 255, .35)` pulsing to none over 1.2s): the current row at the moment it is read.
- **Focus halo** (`box-shadow: 0 0 0 3px var(--cyan-dim)`): focused input.
- **Active underline** (`box-shadow: inset 0 -2px 0 var(--cyan)`): current nav link and selected tab.
- **Menu lift** (`box-shadow: 0 24px 48px -20px rgba(0, 0, 0, .7)`): the mobile menu dropdown.
- **Field lift** (`box-shadow: 0 40px 80px -40px rgba(3, 18, 27, .7)`): the install terminal on the cyan field.

### Named Rules
**The Light, Not Shadow Rule.** Glow is always cyan or violet and always means a path or the current value. Panels on the navy ground are flat; lift them with a lighter navy and a stronger hairline, never a drop shadow.

## Shapes

Crisp, nearly square corners on a strict three-step scale: 4px for controls, rows, tool calls and inputs; 8px for panes, panels, cards, tab bars and the command field; 12px for the large frames (hero stage, guided run, benchmark board, install terminal). All borders are 1px solid hairlines, with one exception: a dashed Strong Hairline separates a tool call's arguments from its result. Circles appear only as small dots (fact bullets, beam endpoints, the recording light). The direction contract asked for square-cornered panels; the build landed on these small radii, and the build is the record.

The lotus mark is a confirmed brand commitment: the L3 lotus fan, five petals built on a 30-60-90 grid with every corner filleted at radius 4 (in mark units), generated from `brand/source`. In this world the centre petal is Recall Cyan, the mid pair Pale Violet and the outer pair Write Violet.

## Components

### Buttons
Compact, confident and square-shouldered.
- **Shape:** gently squared corners (4px).
- **Primary:** Recall Cyan fill, Abyss Ink text, Switzer 600 16px, 48px tall, 22px side padding. Small variant is 40px tall with 16px padding and 15px text (nav).
- **Hover / Focus:** hover lifts to Bright Recall; active nudges down 1px; all transitions 0.2s on `cubic-bezier(0.16, 1, 0.3, 1)`. Focus is a 2px cyan outline offset 3px (Abyss Ink on the cyan field).
- **Ghost:** transparent with a Strong Hairline border and Moon White text; hover turns border and text cyan. Disabled drops to 45% opacity.
- **Copy:** a 36px outlined chip-sized button; after copying it reads "Copied" in cyan on Recall Tint for 1.6s. The Replay control on the stage uses the same style with an inline replay icon.
- **Text link:** Moon White, 1px underline in Strong Hairline offset 5px, with a 14px arrow that slides 3px right on hover as the link turns cyan.

### Command Field
The pipx command in a 56px row: Raised Navy at 80% over the ground, 8px corners, Strong Hairline border, Fragment Mono 12.5px with a Dusk `$` that cannot be selected, and the Copy button at the right edge. It scrolls horizontally on desktop and wraps below 560px.

### Cards / Containers
- **Corner Style:** 8px for panels and cards, 12px for stage-scale frames.
- **Background:** Raised Navy; panes inside the stage use Night Navy at 72%.
- **Shadow Strategy:** flat (see Elevation & Depth).
- **Border:** 1px Blue Hairline; Strong Hairline on emphasised frames. The native Hermes card takes a violet border and a violet-to-navy wash; the recommended comparison choice takes a cyan one.
- **Internal Padding:** 14px panes, 20px cards and panels, 24–26px comparison panels. Panel heads sit on a hairline with the title left and a Dusk note right.

### Inputs / Fields
- **Style:** Raised Navy, Strong Hairline border, 4px corners, 48px tall, cyan caret, Dusk placeholder.
- **Focus:** border turns cyan with a 3px Recall Tint halo.
- **Error:** border turns Soft Coral and a Soft Coral message appears below; success status text turns cyan.

### Navigation
Sticky bar 64px tall on Night Navy at 82% with a saturated 14px backdrop blur and a hairline bottom. The lotus mark and wordmark sit left; links (Switzer 500 15px, Mist) sit right and turn Moon White on hover; the current section gets a 2px cyan underline. The small cyan Install button closes the bar. Below 1020px the links fold into a "Menu" disclosure that opens a 300px Raised Navy dropdown with 48px rows.

### Segments and Tabs
Benchmark filters are segmented buttons in Fragment Mono 13px, 36px tall; pressed is cyan text on Recall Tint with a cyan hairline. Tabs sit in a hairline-bordered 8px tray; the selected tab is Lifted Navy with a 2px cyan underline. Arrow, Home and End keys move between tabs.

### Recall Stage (signature)
The hero's three panes joined by two beams, framed as an illustrative replay. Each session pane shows the user turn, a tool call block and the agent reply. A write call has a violet border at 45% and a Write Tint header in Pale Violet; a read call has a cyan border and a Recall Tint header. The file pane holds the rows: the old value supersedes (its "current" state fades out, "superseded" fades in, the fact dims and a strike draws left to right), the new row lands with a cyan border and a cyan-to-transparent wash, and it flashes when the recall beam arrives. Each beam is a 2px track; a gradient fill grows along it with a glow and lands on a coloured endpoint dot, labelled "write" or "recall".

The whole sequence plays once on load over about 7 seconds (steps rise 8px out of a 4px blur over 0.6s, beams fill over 0.9s) and replays from the Replay control. Under reduced motion every step rests in its final state.

**Memory-id highlight.** Every instance of the new memory id is a button. Hovering or focusing any one of them fills all three (the write result, the row and the recall result) with Recall Cyan, Abyss Ink text and a 3px cyan ring. Old ids stay Dusk and inert.

### Memory Rows
Rows are Raised Navy with 4px corners and a hairline. The top line is Fragment Mono 12px in Dusk (id, key) with the state label right-aligned. Current rows mark their state in cyan; superseded rows drop to Dusk with a strike. In the guided-run table, a row just written flashes a violet wash that fades over 1.4s, and the run terminal shows a violet `$` prompt with new output lines in cyan and a blinking cyan cursor.

### Benchmark Board
A 12px-cornered Raised Navy frame of ranked bars: 8px tracks, Slate fills for other systems, a cyan glowing fill and cyan figure for Teresis, with the Teresis row washed in faint cyan. Figures are Fragment Mono with tabular numerals. Bars grow from the left over 0.7s.

### Write Path Steps
Five numbered columns on the violet field. Each step has a 44 × 3px violet bar on its top rule, a large Pale Violet numeral, a Switzer heading, Field Lavender text and a mono output chip at the bottom. The final step (the recall) switches bar, numeral and chip to cyan.

## Do's and Don'ts

### Do:
- **Do** colour by direction: violet (`#9b7bff`, text `#c6b6ff`) for anything that writes, cyan (`#3be8ff`) for anything that reads or shows the current value.
- **Do** keep superseded values visible in Dusk with a 1px strike, beside the value that replaced them.
- **Do** reserve the solid cyan fill for the one primary action per view; use hairline outlines or translucent tints for everything else.
- **Do** separate surfaces with the three navy layers and 1px blue-tinted hairlines (`rgba(133, 153, 255, 0.16)`, strong `0.3`).
- **Do** keep corners on the 4px / 8px / 12px scale.
- **Do** set every headline in Clash Grotesk 600 with tracking between −0.03em and −0.04em.
- **Do** use `cubic-bezier(0.16, 1, 0.3, 1)` for motion, play sequences once with a way to replay, and show the final state under reduced motion.
- **Do** render the lotus mark with a cyan centre petal and violet pairs, on its 30-60-90 grid with radius-4 corners.

### Don't:
- **Don't** compose a headline beside a terminal screenshot over a row of feature cards; show the trace working instead.
- **Don't** use cyan for a write or violet for a read, and don't add a third accent hue.
- **Don't** put drop shadows under panels on the navy ground; the only neutral shadows are the menu dropdown and the terminal lifted off the cyan field.
- **Don't** drench any section other than the violet write-path and matrix fields and the cyan install field.
- **Don't** set prose, headings or labels in Fragment Mono.
- **Don't** use pill-shaped buttons or corners above 12px.
- **Don't** delete or hide a superseded value to tidy a view.
