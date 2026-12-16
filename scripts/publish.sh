#!/usr/bin/env bash
# Copy the built page and its data into the website repo, at public/aeo/.
# Usage: scripts/publish.sh [path-to-rhyslindmark-website]
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
site="${1:-$HOME/Documents/Code/rhyslindmark-website}"
dest="$site/public/aeo"
[ -f "$here/site/data/results.json" ] || { echo "No results yet: run python3 aeo.py score first." >&2; exit 1; }
rm -rf "$dest"
mkdir -p "$dest"
cp "$here/site/index.html" "$here/site/app.js" "$here/site/style.css" "$dest/"
cp -R "$here/site/data" "$dest/data"
v="$(git -C "$here" rev-parse --short HEAD)"
sed -i '' "s/?v=[A-Za-z0-9]*/?v=$v/g" "$dest/index.html"
# One HTML file per clean path (/aeo/<slug>, /aeo/method, ...) with its own title and social tags.
py="$(command -v python3.13 || command -v python3.12 || command -v python3.11 || echo python3)"
"$py" "$here/scripts/build_pages.py" "$dest"
echo "Copied to $dest (cache key $v). Commit and push the website repo to deploy."
