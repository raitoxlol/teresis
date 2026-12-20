#!/bin/sh
# Run after changing a backdrop or the FAQ still. Needs ImageMagick 7.
set -eu
cd "$(dirname "$0")/../../public/art"
prefix=
if [ "${1:-}" = --winter ]; then prefix=winter-; fi
for name in backdrop-day backdrop-dusk backdrop-night still-faq; do
  magick "$prefix$name.webp" -resize 640x -quality 78 "$prefix$name-640.webp"
done
# The winter portrait has its own tree line.
if [ -n "$prefix" ]; then exit 0; fi
# On a phone the demo panes stack, revealing only the centre of the wide landscape.
magick backdrop-meadow.webp -gravity center -crop 720x900+0+0 +repage -quality 78 backdrop-meadow-portrait.webp
