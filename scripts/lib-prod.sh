# Shared by the production scripts (deploy.sh, backup.sh, restore.sh, prod-init.sh). Sourced, not run.
# Linux servers run these with bash; on Windows use Git Bash (it comes with git).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export MSYS_NO_PATHCONV=1                       # Git Bash: don't rewrite /paths in docker arguments
ROOT="$(pwd -W 2>/dev/null || pwd)"             # a path Docker understands on Windows and Linux
export ENV_FILE="${ENV_FILE:-deploy/production.env}"   # also read by docker-compose.prod.yml

die() { echo "error: $*" >&2; exit 1; }
info() { printf '\n== %s\n' "$*"; }

env_value() {  # env_value NAME DEFAULT: a value from the production env file (no shell evaluation)
  local line
  line=$(grep -E "^$1=" "$ENV_FILE" 2>/dev/null | tail -1 || true)
  if [ -n "$line" ]; then printf '%s' "${line#*=}"; else printf '%s' "$2"; fi
}

[ -f "$ENV_FILE" ] || die "$ENV_FILE not found: run scripts/prod-init.sh first (docs/deployment.md)"
PROJECT="$(env_value COMPOSE_PROJECT_NAME ai-assistant-prod)"
# "https" switches on the Caddy front (docs/domain-and-https.md); empty = plain HTTP on WEB_PORT.
export COMPOSE_PROFILES="$(env_value COMPOSE_PROFILES '')"
C=(docker compose -p "$PROJECT" --env-file "$ENV_FILE" -f docker-compose.yml -f docker-compose.prod.yml)
STATE_DIR=".deploy/$PROJECT"
mkdir -p "$STATE_DIR"

current_version() { cat "$STATE_DIR/current" 2>/dev/null || true; }

api_ready() {  # 0 when /health/ready answers 200 inside the API container
  "${C[@]}" exec -T api python -c "import sys,urllib.request
try: sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5).status == 200 else 1)
except Exception: sys.exit(1)" >/dev/null 2>&1
}

wait_ready() {  # wait_ready SECONDS
  local deadline=$(( $(date +%s) + $1 ))
  until api_ready; do
    [ "$(date +%s)" -ge "$deadline" ] && return 1
    sleep 3
  done
}
