#!/usr/bin/env bash
# Deploy /tmp/ff.tar (made with `git archive HEAD -o ff.tar`) to /opt/facefree.
# Usage on the server:  bash /tmp/deploy_from_tar.sh <commit>
# Backs up the database first, builds, runs the migration, and only then starts the new containers (stops at the first error).
set -euo pipefail
COMMIT="${1:?usage: deploy_from_tar.sh <commit>}"
cd /opt/facefree
C=(docker compose -f deploy/production/docker-compose.prod.yml --env-file deploy/production/.env.production)
if [ -f deploy/production/.render-link ]; then   # render servers connected: keep the tunnel forwarder in the stack (Phase 29)
  C=(docker compose -f deploy/production/docker-compose.prod.yml -f deploy/production/docker-compose.render-link.yml --env-file deploy/production/.env.production)
fi
mkdir -p /root/facefree-db-backups
B="/root/facefree-db-backups/pre-${COMMIT}-$(date -u +%Y%m%dT%H%M%SZ).dump"
"${C[@]}" exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$B"
echo "database backup: $(ls -la "$B")"
tar -xf /tmp/ff.tar
echo "$COMMIT" > DEPLOYED_COMMIT
"${C[@]}" build
"${C[@]}" run --rm migrate
"${C[@]}" up -d
sleep 20
docker ps --format '{{.Names}}  {{.Status}}' | grep facefree
echo "DEPLOYED $COMMIT"
