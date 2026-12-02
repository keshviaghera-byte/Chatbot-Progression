<#
Everyday development commands, all running in Docker (docs/v2-architecture.md section 3.3).
The host only needs Docker and git. First-time setup is still scripts\setup.ps1.

  .\scripts\dev.ps1 up                 build and start the app (UI http://localhost:8080)
  .\scripts\dev.ps1 dev                dev mode with hot reload (UI http://localhost:5173), Ctrl+C to stop
  .\scripts\dev.ps1 down               stop the app (data is kept)
  .\scripts\dev.ps1 test [pytest args] backend unit + integration tests
  .\scripts\dev.ps1 live               opt-in tests against the real Groq API (uses quota)
  .\scripts\dev.ps1 e2e                browser tests in a separate, throw-away stack
  .\scripts\dev.ps1 check              lint, format check, typecheck and frontend build
  .\scripts\dev.ps1 eval [args]        retrieval evaluation on the Kartivo set (no LLM; --help)
  .\scripts\dev.ps1 answers [args]     answer quality with an LLM judge (uses Groq quota; --help)
  .\scripts\dev.ps1 tools-eval [args]  V4 tool use: right tool, arguments, no unsafe calls (Groq quota; --help)
  .\scripts\dev.ps1 memory-eval [args] V5 memory: what is remembered, never stored, and used (Groq quota)
  .\scripts\dev.ps1 migrate            apply database migrations
  .\scripts\dev.ps1 revision "msg"     create a new Alembic migration (autogenerate)
  .\scripts\dev.ps1 shell              shell inside the api container
  .\scripts\dev.ps1 logs [service]     follow logs (default: api)
  .\scripts\dev.ps1 doctor [--live]    self-check of configuration, database and provider
  .\scripts\dev.ps1 create-admin EMAIL create an admin account (prompts for a password)
  .\scripts\dev.ps1 demo-data [--orders-for EMAIL]  V4 demo products (+ demo orders for an account)
  .\scripts\dev.ps1 load [args]        V6 load test in a separate stack (fake LLM; args: load_test.py --help)
  .\scripts\dev.ps1 load-down          remove the load-test stack and its data

If script execution is blocked:  powershell -ExecutionPolicy Bypass -File .\scripts\dev.ps1 <command>
#>
param(
    [Parameter(Position = 0)][string]$Command = "help",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Rest = @()
)
# "Continue": in Windows PowerShell 5.1, "Stop" turns any stderr output of native programs into a
# fatal error. Native commands are checked via $LASTEXITCODE instead (same rule as setup.ps1).
$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)

$devFiles = @("-f", "docker-compose.yml", "-f", "docker-compose.dev.yml")
$e2e = @("-p", "ai-assistant-e2e", "-f", "docker-compose.e2e.yml")
$load = @("-p", "ai-assistant-load", "-f", "docker-compose.load.yml")

function Show-Help { Get-Content $PSCommandPath | Select-Object -Skip 1 -First 25 }

switch ($Command) {
    "up"      { docker compose up -d --build }
    "dev"     { docker compose @devFiles up --build }
    "down"    { docker compose @devFiles down }
    "test"    { docker compose --profile test run --rm --build tests pytest @Rest }
    "live"    { docker compose --profile test run --rm --build tests pytest -m live @Rest }
    "e2e" {
        docker compose @e2e up --build --detach --wait web
        $status = $LASTEXITCODE
        if ($status -eq 0) { docker compose @e2e run --rm seed; $status = $LASTEXITCODE }
        if ($status -eq 0) { docker compose @e2e run --rm runner; $status = $LASTEXITCODE }
        if ($status -ne 0) { docker compose @e2e logs --tail 80 api }
        docker compose @e2e down -v
        exit $status
    }
    "check" {
        docker compose --profile test run --rm --build tests sh -c "ruff check . && ruff format --check ."
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        $frontend = Join-Path (Get-Location) "frontend"
        docker run --rm -v "${frontend}:/app" -v ai-assistant-check-node-modules:/app/node_modules -w /app `
            node:22-alpine sh -c "npm ci --no-audit --no-fund --loglevel=error && npm run typecheck && npm run lint && npm run build"
    }
    "load" {
        # The stack stays up between runs (same data, warm caches); `load-down` removes it.
        docker compose @load up --build --detach --wait api
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
        docker compose @load run --rm seed | Out-Null
        docker compose @load run --rm loader python scripts/load_test.py @Rest
        exit $LASTEXITCODE
    }
    "load-down" { docker compose @load --profile run down -v }
    "eval" {
        $commit = git rev-parse --short HEAD 2>$null
        if (-not $commit) { $commit = "unknown" }
        $dirty = if (git status --porcelain 2>$null) { "yes" } else { "no" }
        docker compose --profile test run --rm --build -e "GIT_COMMIT=$commit" -e "GIT_DIRTY=$dirty" `
            tests python -m app.evaluation.run @Rest
        exit $LASTEXITCODE
    }
    "answers" {
        $commit = git rev-parse --short HEAD 2>$null
        if (-not $commit) { $commit = "unknown" }
        docker compose --profile test run --rm --build -e "GIT_COMMIT=$commit" tests python -m app.evaluation.answers @Rest
        exit $LASTEXITCODE
    }
    "tools-eval" {
        $commit = git rev-parse --short HEAD 2>$null
        if (-not $commit) { $commit = "unknown" }
        docker compose --profile test run --rm --build -e "GIT_COMMIT=$commit" tests python -m app.evaluation.tools @Rest
        exit $LASTEXITCODE
    }
    "memory-eval" {
        $commit = git rev-parse --short HEAD 2>$null
        if (-not $commit) { $commit = "unknown" }
        docker compose --profile test run --rm --build -e "GIT_COMMIT=$commit" tests python -m app.evaluation.memory @Rest
        exit $LASTEXITCODE
    }
    "migrate" { docker compose exec api alembic upgrade head }
    "revision" {
        if ($Rest.Count -lt 1) { Write-Host 'usage: .\scripts\dev.ps1 revision "message"'; exit 2 }
        docker compose --profile test run --rm tests alembic revision --autogenerate -m $Rest[0]
    }
    "shell"   { docker compose exec api sh }
    "logs"    { if ($Rest.Count -ge 1) { docker compose logs -f $Rest[0] } else { docker compose logs -f api } }
    "doctor"  { docker compose exec api python -m app.doctor @Rest }
    "create-admin" {
        if ($Rest.Count -lt 1) { Write-Host 'usage: .\scripts\dev.ps1 create-admin <email>'; exit 2 }
        docker compose exec api python -m app.cli create-admin --email $Rest[0]
    }
    "demo-data" { docker compose exec api python -m app.tools.demo_data @Rest }
    default   { Show-Help; if ($Command -ne "help") { exit 2 } }
}
exit $LASTEXITCODE
