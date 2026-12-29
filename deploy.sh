#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

OLD_HEAD="$(git rev-parse HEAD)"
git pull --ff-only origin main
NEW_HEAD="$(git rev-parse HEAD)"

if [ "$OLD_HEAD" = "$NEW_HEAD" ]; then
  echo "Already up to date ($NEW_HEAD)."
  exit 0
fi

echo "Updated $OLD_HEAD -> $NEW_HEAD"

docker compose -f compose.yaml up -d --build

if ! git diff --quiet "$OLD_HEAD" "$NEW_HEAD" -- Caddyfile; then
  echo "Caddyfile changed — restarting caddy..."
  docker compose -f compose.yaml restart caddy
fi

docker compose -f compose.yaml ps
docker compose -f compose.yaml exec -T pocksy python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=5).read().decode())"
