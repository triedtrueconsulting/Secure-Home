#!/usr/bin/env bash
# Make secure-home-truenas.zip, the folder that goes on the NAS.
#   ./package.sh [output-folder]
# Needs Node.js 20 or newer, npm, python3 and internet.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(dirname "$here")
out=$(realpath -m "${1:-$here/build}")
folder=$out/secure-home

for part in frigate/app.py web/package.json tapo-bridge/Dockerfile; do
  [ -e "$repo/$part" ] || { echo "$part is missing. Merge the Frigate and Tapo bridge pull requests first." >&2; exit 1; }
done
version=$(sed -n 's/^VERSION = //p' "$repo/Makefile")
grep -q "image: ghcr.io/blakeblackshear/frigate:$version\$" "$here/compose.yaml" || {
  echo "compose.yaml must use Frigate $version, like the Makefile" >&2
  exit 1
}

(
  cd "$repo/web"
  [ -d node_modules ] || npm ci
  npm run build
)

rm -rf "$folder"
mkdir -p "$folder/config" "$folder/recordings"
cp "$here"/{README.md,compose.yaml,tapo.yaml,settings.env,tapo-cameras.yml,truenas-app.yaml} "$folder/"
# The guide for the bridge is inside this folder, not next to it.
sed -i "s,](../tapo-bridge/,](tapo-bridge/," "$folder/README.md"
# Those apps are installed on their own, from their own text.
sed -i "/^- \[Clip copies\]/,/^$/d" "$folder/README.md"
sed -i "s,\[the app for that\](command/README.md),the app in \`secure-home.yaml\`," "$folder/README.md"
cp -r "$here/app" "$repo/tapo-bridge" "$folder/"
rm -rf "$folder/tapo-bridge/tests"
cp -r "$repo/frigate" "$repo/migrations" "$folder/app/"
rm -rf "$folder/app/frigate/test"
commit=$(git -C "$repo" rev-parse --short HEAD)
echo "VERSION = \"$version-$commit\"" >"$folder/app/frigate/version.py"
cp -r "$repo/web/dist" "$folder/app/web"
# As in docker/main/Dockerfile
mv "$folder"/app/web/BASE_PATH/monacoeditorwork/* "$folder/app/web/assets/"
rm -rf "$folder/app/web/BASE_PATH"
cp "$repo/LICENSE" "$folder/app/"
find "$folder" -name __pycache__ -prune -exec rm -rf {} +

rm -f "$out/secure-home-truenas.zip"
(cd "$out" && python3 -m zipfile -c secure-home-truenas.zip secure-home)
ls -lh "$out/secure-home-truenas.zip"
