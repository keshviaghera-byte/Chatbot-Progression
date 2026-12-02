#!/usr/bin/env bash
# Deploy or upgrade the production stack (docs/deployment.md, docs/operations.md).
#
#   scripts/deploy.sh                 build the current git commit, back up, start it, check it, keep it
#   scripts/deploy.sh --rollback      go back to the version that ran before the last deploy
#   scripts/deploy.sh --status        show the running version, the previous one and container health
#
# A deploy: 1) builds images tagged with the git commit; 2) takes a backup if a database exists
# (scripts/backup.sh); 3) starts the new version (the API applies database migrations on start);
# 4) waits until /health/ready is OK. If that fails it starts the previous version again automatically and
# prints how to restore the pre-deploy backup in case the new version changed the database.
source "$(dirname "$0")/lib-prod.sh"

case "${1:-}" in
  --status)
    echo "project:  $PROJECT"
    echo "current:  $(current_version)"
    echo "previous: $(cat "$STATE_DIR/previous" 2>/dev/null || echo none)"
    "${C[@]}" ps
    exit 0
    ;;
  --rollback)
    target=$(cat "$STATE_DIR/previous" 2>/dev/null || true)
    [ -n "$target" ] || die "no previous version recorded in $STATE_DIR/previous"
    docker image inspect "ai-assistant-api:$target" >/dev/null 2>&1 || die "image ai-assistant-api:$target is gone"
    info "rolling back $(current_version) -> $target"
    scripts/backup.sh "pre-rollback-$target"
    APP_VERSION="$target" "${C[@]}" up -d --wait --wait-timeout 300 api eval-worker web
    wait_ready 120 || die "the previous version is not healthy either: see docs/operations.md (restore a backup)"
    echo "$(current_version)" > "$STATE_DIR/previous"
    echo "$target" > "$STATE_DIR/current"
    echo "$(date -u +%FT%TZ) rollback $target" >> "$STATE_DIR/history"
    info "rolled back to $target"
    exit 0
    ;;
  "") ;;
  *) die "unknown option $1 (use --status or --rollback)" ;;
esac

[ -s "${SECRETS_DIR:-./secrets}/groq_api_key" ] || die "secrets/groq_api_key missing: run scripts/prod-init.sh"
[ -s "${SECRETS_DIR:-./secrets}/postgres_password" ] || die "secrets/postgres_password missing: run scripts/prod-init.sh"

version="$(git rev-parse --short HEAD)"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  version="$version-dirty"
  echo "warning: uncommitted changes are included; the version is $version"
fi
version="${DEPLOY_VERSION:-$version}"   # tests: deploy an image that was prepared separately
previous="$(current_version)"

if [ "${DEPLOY_SKIP_BUILD:-0}" != "1" ]; then
  info "building $version"
  APP_VERSION="$version" "${C[@]}" build api web
fi

if "${C[@]}" ps --status running --services 2>/dev/null | grep -qx db; then
  info "backing up before the deploy"
  scripts/backup.sh "pre-deploy-$version"
else
  echo "no running database yet: first deploy, nothing to back up"
fi

info "starting $version"
if APP_VERSION="$version" "${C[@]}" up -d --wait --wait-timeout 300 && wait_ready 120; then
  [ -n "$previous" ] && [ "$previous" != "$version" ] && echo "$previous" > "$STATE_DIR/previous"
  echo "$version" > "$STATE_DIR/current"
  echo "$(date -u +%FT%TZ) deploy $version" >> "$STATE_DIR/history"
  info "deployed $version"
  "${C[@]}" ps
  echo
  echo "UI: http://localhost:$(env_value WEB_PORT 8080)  (PUBLIC_URL: $(env_value PUBLIC_URL '-'))"
  exit 0
fi

echo "the new version did not become healthy; last API log lines:" >&2
"${C[@]}" logs --tail 40 api >&2 || true
if [ -n "$previous" ]; then
  info "automatic rollback to $previous"
  APP_VERSION="$previous" "${C[@]}" up -d --wait --wait-timeout 300 api eval-worker web || true
  if wait_ready 120; then
    echo "$(date -u +%FT%TZ) failed $version, rolled back to $previous" >> "$STATE_DIR/history"
    echo "Rolled back to $previous. If $version changed the database (a migration), restore the backup"
    echo "taken just before it: scripts/restore.sh backups/$PROJECT/<newest pre-deploy-$version> --yes"
  else
    echo "The previous version is not healthy either. Follow docs/operations.md -> 'Restore a backup'." >&2
  fi
fi
exit 1
