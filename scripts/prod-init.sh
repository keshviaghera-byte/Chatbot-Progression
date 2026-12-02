#!/usr/bin/env bash
# First-time production setup (docs/deployment.md step 3): creates deploy/production.env from the example
# and the secret files in secrets/ (a random database password; the Groq key from GROQ_API_KEY or a prompt).
# Safe to run again: existing files are kept.
set -euo pipefail
cd "$(dirname "$0")/.."
SECRETS="${SECRETS_DIR:-./secrets}"
# 32 random letters and digits. No pipe into `head`: with pipefail its SIGPIPE would abort the script.
random_password() {
  local raw
  raw=$(LC_ALL=C tr -dc 'A-Za-z0-9' < <(head -c 2048 /dev/urandom))
  printf '%s' "${raw:0:32}"
}
mkdir -p "$SECRETS" deploy

if [ ! -f deploy/production.env ]; then
  cp deploy/production.env.example deploy/production.env
  echo "created deploy/production.env (edit PUBLIC_URL, ports and the business settings)"
else
  echo "kept deploy/production.env"
fi

if [ ! -s "$SECRETS/postgres_password" ]; then
  # 32 random letters and digits (no characters that need quoting anywhere).
  random_password > "$SECRETS/postgres_password"
  echo "created $SECRETS/postgres_password (random)"
else
  echo "kept $SECRETS/postgres_password"
fi

if [ ! -s "$SECRETS/groq_api_key" ]; then
  key="${GROQ_API_KEY:-}"
  if [ -z "$key" ]; then
    read -r -s -p "GroqCloud API key (input hidden, from https://console.groq.com/keys): " key
    echo
  fi
  [ -n "$key" ] || { echo "no key given: create $SECRETS/groq_api_key later" >&2; exit 1; }
  printf '%s' "$key" > "$SECRETS/groq_api_key"
  echo "created $SECRETS/groq_api_key"
else
  echo "kept $SECRETS/groq_api_key"
fi

chmod 600 "$SECRETS"/groq_api_key "$SECRETS"/postgres_password 2>/dev/null || true
echo
echo "Next: edit deploy/production.env, then run scripts/deploy.sh (docs/deployment.md)."
