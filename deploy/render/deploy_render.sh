#!/usr/bin/env bash
# Deploy /tmp/ff.tar (the SAME tar already deployed to the main server) to this render server's /opt/facefree.
# Usage on the render server:  bash /tmp/deploy_render.sh <commit>
# Deploy the main server first: it runs the database migration; this server never migrates.
set -euo pipefail
COMMIT="${1:?usage: deploy_render.sh <commit>}"
mkdir -p /opt/facefree && cd /opt/facefree
ping -c 1 -W 3 10.77.0.1 >/dev/null || { echo "the tunnel to the main server (10.77.0.1) is down: run wireguard.sh first"; exit 1; }
C=(docker compose -f deploy/render/docker-compose.render.yml)
# like the main deploy: a video running now is interrupted; lease recovery re-queues it (or stops it with its credit returned
# if a paid step was in flight). Deploy when Admin shows this server idle to avoid that.
tar -xf /tmp/ff.tar
echo "$COMMIT" > DEPLOYED_COMMIT
[ -f deploy/render/.env.render ] || { echo "deploy/render/.env.render is missing (copy the main server's .env.production, see README)"; exit 1; }
"${C[@]}" build worker
"${C[@]}" up -d
sleep 20
docker ps --format '{{.Names}}  {{.Status}}' | grep facefree-render
"${C[@]}" logs --tail 20 link
echo "DEPLOYED $COMMIT to the render server"
