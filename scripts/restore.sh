#!/usr/bin/env bash
# Restore the production stack from a backup made by scripts/backup.sh (docs/operations.md).
#
#   scripts/restore.sh backups/<project>/<backup folder> --yes
#
# REPLACES the current database and uploaded files with the backup's. It checks the checksums first, stops
# the app (the database keeps running), recreates the database from the dump, restores the files, then
# starts the app; the API applies any newer migrations on start. Without --yes it only checks the backup.
source "$(dirname "$0")/lib-prod.sh"

dir="${1:-}"
[ -n "$dir" ] && [ -d "$dir" ] || die "usage: scripts/restore.sh <backup folder> --yes"
user="${POSTGRES_USER:-assistant}"

info "checking $dir"
( cd "$dir" && sha256sum -c SHA256SUMS ) || die "checksums don't match: the backup is damaged"
cat "$dir/manifest.txt"
if [ "${2:-}" != "--yes" ]; then
  echo
  echo "The backup is intact. Add --yes to REPLACE the current data of '$PROJECT' with it."
  exit 0
fi

info "stopping the app (the database stays up)"
"${C[@]}" up -d --wait db
"${C[@]}" stop api eval-worker web

info "recreating the database from the dump"
"${C[@]}" exec -T db psql -U "$user" -d postgres -v ON_ERROR_STOP=1 \
  -c "DROP DATABASE IF EXISTS assistant WITH (FORCE)" -c "CREATE DATABASE assistant"
"${C[@]}" exec -T db pg_restore -U "$user" -d assistant --no-owner --exit-on-error < "$dir/assistant.dump"

if [ -f "$dir/uploads.tar.gz" ]; then
  info "restoring uploaded files"
  volume="${PROJECT}_uploads"
  docker volume create "$volume" >/dev/null
  docker run --rm -v "$volume:/data" -v "$ROOT/$dir:/in:ro" alpine:3.22 \
    sh -c 'find /data -mindepth 1 -delete && tar xzf /in/uploads.tar.gz -C /data'
fi

info "starting the app"
version="$(current_version)"
APP_VERSION="${version:-latest}" "${C[@]}" up -d --wait --wait-timeout 300
wait_ready 120 || die "the app did not become healthy after the restore: check '${C[*]} logs api'"
info "restored $dir into $PROJECT"
