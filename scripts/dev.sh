#!/usr/bin/env bash
# Everyday development commands, all running in Docker (docs/v2-architecture.md §3.3).
# The host only needs Docker and git. First-time setup is still scripts/setup.sh.
#
#   ./scripts/dev.sh up                 build and start the app (UI http://localhost:8080)
#   ./scripts/dev.sh dev                dev mode with hot reload (UI http://localhost:5173), Ctrl+C to stop
#   ./scripts/dev.sh down               stop the app (data is kept)
#   ./scripts/dev.sh test [pytest args] backend unit + integration tests
#   ./scripts/dev.sh live               opt-in tests against the real Groq API (uses quota)
#   ./scripts/dev.sh e2e                browser tests in a separate, throw-away stack
#   ./scripts/dev.sh eval [args]        retrieval evaluation on the Kartivo set (no LLM; --help)
#   ./scripts/dev.sh answers [args]     answer quality with an LLM judge (uses Groq quota; --help)
#   ./scripts/dev.sh tools-eval [args]  V4 tool use: right tool, arguments, no unsafe calls (Groq quota; --help)
#   ./scripts/dev.sh memory-eval [args] V5 memory: what is remembered, never stored, and used (Groq quota)
#   ./scripts/dev.sh check              lint, format check, typecheck and frontend build
#   ./scripts/dev.sh migrate            apply database migrations
#   ./scripts/dev.sh revision "msg"     create a new Alembic migration (autogenerate)
#   ./scripts/dev.sh shell              shell inside the api container
#   ./scripts/dev.sh logs [service]     follow logs (default: api)
#   ./scripts/dev.sh doctor [--live]    self-check of configuration, database and provider
#   ./scripts/dev.sh create-admin EMAIL create an admin account (prompts for a password)
#   ./scripts/dev.sh demo-data [--orders-for EMAIL]  V4 demo products (+ demo orders for an account)
#   ./scripts/dev.sh load [args]        V6 load test in a separate stack (fake LLM; args: load_test.py --help)
#   ./scripts/dev.sh load-down          remove the load-test stack and its data
set -euo pipefail
cd "$(dirname "$0")/.."
# Git Bash on Windows rewrites arguments that look like paths (e.g. `-w /app` becomes
# `C:/Program Files/Git/app`). Turn that off, and give Docker a Windows-style host path.
export MSYS_NO_PATHCONV=1
HOST_ROOT="$(pwd -W 2>/dev/null || pwd)"

DEV_FILES=(-f docker-compose.yml -f docker-compose.dev.yml)
E2E=(-p ai-assistant-e2e -f docker-compose.e2e.yml)
LOAD=(-p ai-assistant-load -f docker-compose.load.yml)

cmd="${1:-help}"
shift || true

case "$cmd" in
  up)       docker compose up -d --build ;;
  dev)      docker compose "${DEV_FILES[@]}" up --build ;;
  down)     docker compose "${DEV_FILES[@]}" down ;;
  test)     docker compose --profile test run --rm --build tests pytest "$@" ;;
  live)     docker compose --profile test run --rm --build tests pytest -m live "$@" ;;
  e2e)
    status=0
    docker compose "${E2E[@]}" up --build --detach --wait web \
      && docker compose "${E2E[@]}" run --rm seed \
      && docker compose "${E2E[@]}" run --rm runner || status=$?
    if [ "$status" -ne 0 ]; then docker compose "${E2E[@]}" logs --tail 80 api; fi
    docker compose "${E2E[@]}" down -v
    exit "$status"
    ;;
  load)
    # The stack stays up between runs (same data, warm caches); `load-down` removes it.
    docker compose "${LOAD[@]}" up --build --detach --wait api
    docker compose "${LOAD[@]}" run --rm seed >/dev/null
    docker compose "${LOAD[@]}" run --rm loader python scripts/load_test.py "$@"
    ;;
  load-down) docker compose "${LOAD[@]}" --profile run down -v ;;
  eval)
    dirty=$( [ -n "$(git status --porcelain 2>/dev/null)" ] && echo yes || echo no )
    docker compose --profile test run --rm --build -e GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)" \
      -e GIT_DIRTY="$dirty" -e RERANK_CACHE_DIR=/rerank-cache -v ai-assistant-rerank-cache:/rerank-cache \
      tests python -m app.evaluation.run "$@"
    ;;
  answers)
    docker compose --profile test run --rm --build -e GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)" \
      tests python -m app.evaluation.answers "$@"
    ;;
  tools-eval)
    docker compose --profile test run --rm --build -e GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"       tests python -m app.evaluation.tools "$@"
    ;;
  memory-eval)
    docker compose --profile test run --rm --build -e GIT_COMMIT="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)" \
      tests python -m app.evaluation.memory "$@"
    ;;
  check)
    docker compose --profile test run --rm --build tests sh -c "ruff check . && ruff format --check ."
    docker run --rm -v "$HOST_ROOT/frontend:/app" -v ai-assistant-check-node-modules:/app/node_modules -w /app \
      node:22-alpine sh -c "npm ci --no-audit --no-fund --loglevel=error && npm run typecheck && npm run lint && npm run build"
    ;;
  migrate)  docker compose exec api alembic upgrade head ;;
  revision)
    [ $# -ge 1 ] || { echo "usage: $0 revision \"message\""; exit 2; }
    docker compose --profile test run --rm tests alembic revision --autogenerate -m "$1"
    ;;
  shell)    docker compose exec api sh ;;
  logs)     docker compose logs -f "${1:-api}" ;;
  doctor)   docker compose exec api python -m app.doctor "$@" ;;
  create-admin)
    [ $# -ge 1 ] || { echo "usage: $0 create-admin <email>"; exit 2; }
    docker compose exec api python -m app.cli create-admin --email "$1"
    ;;
  demo-data) docker compose exec api python -m app.tools.demo_data "$@" ;;
  help|-h|--help) sed -n '2,25p' "$0" ;;
  *) echo "Unknown command: $cmd"; sed -n '2,25p' "$0"; exit 2 ;;
esac
