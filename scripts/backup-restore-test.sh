#!/usr/bin/env bash
# V6 step 7: prove that deploy, rollback, backup and restore work (roadmap §39, §40.1/§40.3/§40.9).
#
#   ./scripts/backup-restore-test.sh
#
# Builds a throw-away production stack (docker-compose.prod.yml, project ai-assistant-restoretest, port
# 8091, its own secrets in .deploy/rt/) with the real deploy script, then:
#   1. seeds an admin, a customer, a chat and three indexed documents, and records a snapshot;
#   2. deploys a deliberately broken version and checks that deploy.sh rolls back by itself;
#   3. backs up, DESTROYS the stack and its volumes, starts an empty one and restores the backup;
#   4. checks row counts, search results, an uploaded file's checksum and the customer's login and chat.
# No LLM is called (the provider URL points nowhere). Everything is removed at the end.
# Needs ~2.5 GB of free memory: stop the dev stack first on a small machine. Windows: run in Git Bash.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
WORK=.deploy/rt
export ENV_FILE="$WORK/production.env" SECRETS_DIR="./$WORK/secrets"
PROJECT=ai-assistant-restoretest
C=(docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.prod.yml)
FAILED=0
pass() { echo "   PASS  $*"; }
fail() { echo "   FAIL  $*"; FAILED=$((FAILED + 1)); }
# 32 random letters and digits. No pipe into `head`: with pipefail its SIGPIPE would abort the script.
random_password() {
  local raw
  raw=$(LC_ALL=C tr -dc 'A-Za-z0-9' < <(head -c 2048 /dev/urandom))
  printf '%s' "${raw:0:32}"
}
info() { printf '\n== %s\n' "$*"; }

cleanup() {
  info "cleanup"
  "${C[@]}" --profile https down -v --remove-orphans >/dev/null 2>&1 || true
  docker image rm ai-assistant-api:rt-broken ai-assistant-web:rt-broken >/dev/null 2>&1 || true
  rm -rf "$WORK" "backups/$PROJECT" ".deploy/$PROJECT"
}
trap cleanup EXIT

info "setup: secrets and settings for the test stack"
cleanup >/dev/null 2>&1
mkdir -p "$WORK/secrets"
printf 'gsk_restore_test_not_a_real_key' > "$WORK/secrets/groq_api_key"
random_password > "$WORK/secrets/postgres_password"
cat > "$ENV_FILE" <<EOF
COMPOSE_PROJECT_NAME=$PROJECT
WEB_BIND=127.0.0.1
WEB_PORT=8091
GROQ_BASE_URL=http://127.0.0.1:9/v1
LOG_LEVEL=WARNING
EOF

info "1. first deploy with scripts/deploy.sh"
scripts/deploy.sh > "$WORK/deploy.log" 2>&1 || { tail -30 "$WORK/deploy.log"; exit 1; }
good=$(cat ".deploy/$PROJECT/current")
echo "   deployed version $good"
"${C[@]}" exec -T api sh -c "echo 'restore-admin-password-1' | python -m app.cli create-admin --email restore-admin@example.com --password-stdin" >/dev/null
snapshot=$("${C[@]}" exec -T api python - seed < backend/scripts/restore_check.py | tail -1)
echo "   snapshot: $snapshot"

info "2. a broken release is rolled back automatically"
printf 'FROM ai-assistant-api:%s\nENTRYPOINT ["sh", "-c", "echo broken on purpose; exit 1"]\n' "$good" \
  | docker build -q -t ai-assistant-api:rt-broken - >/dev/null
docker tag "ai-assistant-web:$good" ai-assistant-web:rt-broken
if DEPLOY_VERSION=rt-broken DEPLOY_SKIP_BUILD=1 scripts/deploy.sh >"$WORK/broken.log" 2>&1; then
  fail "deploy.sh reported success for a broken version"
else
  grep -q "automatic rollback to $good" "$WORK/broken.log" && pass "deploy.sh detected the failure and rolled back" \
    || fail "no automatic rollback (see $WORK/broken.log)"
fi
running=$(docker inspect "$("${C[@]}" ps -q api)" --format '{{.Config.Image}}')
[ "$running" = "ai-assistant-api:$good" ] && pass "the API runs $good again" || fail "the API runs $running"
[ "$(cat ".deploy/$PROJECT/current")" = "$good" ] && pass "the recorded version is still $good" \
  || fail "recorded version changed"
"${C[@]}" exec -T api python - verify "$snapshot" < backend/scripts/restore_check.py >/dev/null \
  && pass "data unchanged after the failed deploy" || fail "data changed by the failed deploy"
ls -d "backups/$PROJECT"/*pre-deploy-rt-broken >/dev/null 2>&1 && pass "a backup was taken before the deploy" \
  || fail "no pre-deploy backup"

info "3. backup, destroy everything, restore into an empty stack"
scripts/backup.sh restore-test >/dev/null
backup=$(ls -d "backups/$PROJECT"/*-restore-test | tail -1)
echo "   backup: $backup ($(du -sh "$backup" | cut -f1))"
"${C[@]}" down -v >/dev/null 2>&1
docker volume inspect "${PROJECT}_pgdata" >/dev/null 2>&1 && fail "the database volume survived down -v" \
  || pass "stack and volumes destroyed"
APP_VERSION="$good" "${C[@]}" up -d --wait --wait-timeout 300 >/dev/null 2>&1
empty=$("${C[@]}" exec -T db psql -U assistant -d assistant -tAc "select count(*) from users" | tr -d '\r')
[ "$empty" = "0" ] && pass "a fresh, empty stack is running" || fail "the new stack is not empty ($empty users)"
scripts/restore.sh "$backup" --yes >"$WORK/restore.log" 2>&1 && pass "restore.sh finished" \
  || { fail "restore.sh failed"; tail -20 "$WORK/restore.log"; }

info "4. verify the restored data"
if "${C[@]}" exec -T api python - verify "$snapshot" < backend/scripts/restore_check.py; then
  pass "counts, search results, files and accounts match the snapshot"
else
  fail "restored data differs"
fi

info "result: $FAILED failed check(s)"
exit "$FAILED"
