#!/usr/bin/env bash
# Runs ON THE SERVER. It is the forced command of the CI deploy key (see README), so the
# key can do nothing but this: pull main, rebuild, health-check, roll back on failure.
# Whatever command the SSH client asks for is ignored.
#
# The whole body is inside { ... } so bash parses it fully before running: the script
# updates itself with git reset, and must not read the new file halfway through.
{
set -euo pipefail
APP_DIR="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
HEALTH_URL="http://127.0.0.1:8010/healthz"
cd "$APP_DIR"

exec 9>"$APP_DIR/.deploy.lock"
flock -w 600 9 || { echo "another deploy is still running"; exit 1; }

log() { echo "$(date -u +%FT%TZ) $*" | tee -a "$APP_DIR/deploy.log"; }

healthy() {
  for _ in $(seq 1 60); do
    curl -fsS "$HEALTH_URL" >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

[ -f .env ] || { log "ERROR: .env missing in $APP_DIR"; exit 1; }

PREV=$(git rev-parse HEAD)
git fetch --quiet origin main
NEW=$(git rev-parse origin/main)
log "deploy start: ${PREV:0:7} -> ${NEW:0:7}"

git reset --quiet --hard "$NEW"
if docker compose up -d --build --remove-orphans && healthy; then
  docker image prune -f >/dev/null 2>&1 || true
  log "deploy ok: ${NEW:0:7}"
  exit 0
fi

log "deploy FAILED for ${NEW:0:7}, rolling back to ${PREV:0:7}"
docker compose logs --tail 40 || true
git reset --quiet --hard "$PREV"
docker compose up -d --build --remove-orphans && healthy && log "rollback ok: ${PREV:0:7}" || log "ROLLBACK FAILED"
exit 1
}
