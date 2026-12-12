#!/bin/sh
# Run after changing a backdrop or the FAQ still. Needs ImageMagick 7.
set -eu
cd "$(dirname "$0")/../../public/art"
for name in backdrop-day backdrop-dusk backdrop-night still-faq; do
  magick "$name.webp" -resize 640x -quality 78 "$name-640.webp"
done
# On a phone the demo panes stack, revealing only the centre of the wide landscape.
magick backdrop-meadow.webp -gravity center -crop 720x900+0+0 +repage -quality 78 backdrop-meadow-portrait.webp
