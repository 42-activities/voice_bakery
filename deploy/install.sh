#!/usr/bin/env bash
# Run on the server, from the project directory, as root (or with sudo):
#   sudo bash deploy/install.sh you@example.com
# Idempotent. Adds one nginx site for bakery.naurzalinov.me; leaves other sites alone.
set -euo pipefail
DOMAIN=bakery.naurzalinov.me
EMAIL=${1:?usage: install.sh EMAIL-for-certificate-notices}
cd "$(dirname "$0")/.."

command -v docker >/dev/null || { echo "Docker missing: curl -fsSL https://get.docker.com | sh"; exit 1; }
docker compose version >/dev/null || { echo "Docker Compose plugin missing (apt install docker-compose-plugin)"; exit 1; }
command -v nginx >/dev/null || { echo "nginx missing"; exit 1; }
[ -f .env ] || { cp deploy/env.example .env; chmod 600 .env; echo "Created .env: fill in ANTHROPIC_API_KEY, STAFF_PASSWORD, DEMO_ACCESS_CODE, then rerun."; exit 1; }
grep -q '^ANTHROPIC_API_KEY=.\+' .env && grep -q '^STAFF_PASSWORD=.\+' .env && grep -q '^DEMO_ACCESS_CODE=.\+' .env \
  || { echo ".env is missing ANTHROPIC_API_KEY, STAFF_PASSWORD or DEMO_ACCESS_CODE"; exit 1; }
if ss -ltn | grep -q '127.0.0.1:8010 ' && ! docker compose ps --status running | grep -q bakery; then
  echo "Port 8010 is already used by something else; change it in docker-compose.yml and deploy/nginx-bakery.conf"; exit 1
fi

docker compose up -d --build
for i in $(seq 1 30); do curl -fs http://127.0.0.1:8010/healthz >/dev/null && break; sleep 1; done
curl -fs http://127.0.0.1:8010/healthz >/dev/null || { docker compose logs --tail 50; exit 1; }

SITE=/etc/nginx/sites-available/$DOMAIN
if [ ! -f "$SITE" ]; then
  cp deploy/nginx-bakery.conf "$SITE"
  ln -sf "$SITE" /etc/nginx/sites-enabled/$DOMAIN
  nginx -t && systemctl reload nginx
fi

if ! grep -q "listen 443" "$SITE"; then
  command -v certbot >/dev/null || apt-get install -y certbot python3-certbot-nginx
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect
fi
echo "Done: https://$DOMAIN  (staff: https://$DOMAIN/admin)"
