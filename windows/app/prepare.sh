#!/usr/bin/env bash
# Collect what the app shares with the rest of the repository. Needs ImageMagick and rsvg.
#   ./prepare.sh [folder with the engine, made by ../engine/build.sh]
set -euo pipefail
cd "$(dirname "$0")"
web=../../usb-os/secure_home/web
sounds=../../android/app/res/raw
target=assets/generated
rm -rf "$target"
mkdir -p "$target/fonts"
cp "$web/logo.svg" "$target/"
cp "$web"/fonts/ibm-plex-sans-latin-{400,500}-normal.woff2 "$target/fonts/"
cp "$sounds"/{notice,urgent}.ogg "$target/"
cp -r ../../usb-os/secure_home/sounds "$target/"

# The logo on a dark tile, so that it shows on light and dark taskbars
{
  echo '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" rx="10" fill="#19191b"/><g transform="translate(8 8)">'
  sed 's/<svg[^>]*>//; s/<\/svg>//' "$target/logo.svg"
  echo '</g></svg>'
} >"$target/icon.svg"
sizes=()
for size in 16 20 24 32 40 48 64 128 256; do
  rsvg-convert -w "$size" -h "$size" "$target/icon.svg" -o "$target/icon-$size.png"
  sizes+=("$target/icon-$size.png")
done
convert "${sizes[@]}" "$target/icon.ico"
mv "$target/icon-256.png" "$target/icon.png"
rm "$target"/icon-*.png "$target/icon.svg"

if [ -n "${1:-}" ]; then
  mkdir -p engine
  cp "$1"/{engine.tar.gz,payload.tar.gz,engine-version.txt} engine/
fi
