#!/usr/bin/env bash
# V6 step 4: load and fault tests (roadmap §38) against the throw-away load stack (docker-compose.load.yml).
# Results: docs/eval/perf/faults-*.json and the summary lines printed here; the write-up is in
# docs/eval/performance.md ("Step 4"). Uses the fake LLM (no quota) unless LOAD_PROVIDER=groq.
#
#   ./scripts/fault-tests.sh            all scenarios (~20 min on the development laptop)
#   ./scripts/fault-tests.sh db restart only these (burst, user_limit, flaky, outage, db, abort, restart, ingest)
#
# On Windows run it from Git Bash. Stop the dev stack first on a small machine (it needs ~3 GB).
set -uo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
C=(docker compose -p ai-assistant-load -f docker-compose.load.yml)
DB=ai-assistant-load-db-1
API=ai-assistant-load-api-1
FAILURES=0

say() { printf '\n== %s\n' "$*"; }
check() {  # check "description" condition-exit-code
  if [ "$2" -eq 0 ]; then echo "   PASS  $1"; else echo "   FAIL  $1"; FAILURES=$((FAILURES + 1)); fi
}
sql() { docker exec "$DB" psql -U assistant -d assistant -tAc "$1"; }
ready() {  # HTTP status of /health/ready, from inside the API container
  "${C[@]}" exec -T api python -c "import urllib.request,urllib.error
try: print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=5).status)
except urllib.error.HTTPError as e: print(e.code)
except Exception: print(0)" 2>/dev/null
}
api_up() {  # (re)start the API with the current environment and wait until healthy
  "${C[@]}" up -d --wait api >/dev/null 2>&1
}
load() {  # load LABEL [load_test.py args...]
  local label=$1; shift
  # --no-deps: otherwise `run` recreates the API with default settings, undoing the scenario's own.
  "${C[@]}" run --rm --no-deps -T loader python scripts/load_test.py --summary --label "faults-$label" \
    --out "/results/faults-$label.json" "$@" 2>/dev/null | tail -1
}
restarts() { docker inspect "$API" --format '{{.RestartCount}} oom={{.State.OOMKilled}} started={{.State.StartedAt}}'; }
SELECTED=("$@")
want_s() {  # run this scenario? (all when none were named)
  [ ${#SELECTED[@]} -eq 0 ] && return 0
  local s; for s in "${SELECTED[@]}"; do [ "$s" = "$1" ] && return 0; done; return 1
}

say "setup: build, start, admin, knowledge base"
"${C[@]}" up --build -d --wait api >/dev/null 2>&1 || { echo "load stack did not start"; exit 1; }
"${C[@]}" run --rm -T seed >/dev/null 2>&1
load warmup --users 1 --turns 1 --kb-dir /kb

if want_s burst; then
  say "1. burst: 40 users start at the same moment"
  out=$(load burst --users 40 --turns 1); echo "   $out"
  echo "$out" | grep -q "ok 40/40"; check "every reply in a 40-user burst completes" $?
fi

if want_s user_limit; then
  # A token bucket (capacity = the per-minute limit, refilled continuously): at 10/min, 26 quick messages
  # in ~40 s exceed it, at the default 20/min they don't.
  say "2. one user sends faster than the per-user limit (10 per minute for this test)"
  LOAD_CHAT_RATE=10 api_up
  out=$(load user-limit --users 1 --turns 26); echo "   $out"
  echo "$out" | grep -q "'http_429'"; check "extra messages are refused with 429 (not queued, not 5xx)" $?
  echo "$out" | grep -qE "'http_5[0-9]{2}'"; check "no server errors" $((1 - $?))
  api_up
fi

if want_s flaky; then
  say "3. flaky provider: 30% of LLM calls fail (503) before any output"
  FAKE_FAILURE_RATE=0.3 api_up
  out=$(load flaky --users 10 --turns 3); echo "   $out"
  fb=$(sql "select count(*) from llm_calls where route='fallback' and created_at > now() - interval '5 minutes'")
  echo "   fallback answers in the last 5 min: $fb"
  [ "${fb:-0}" -gt 0 ]; check "the fallback model answers some turns" $?
  echo "$out" | grep -qE "'http_5[0-9]{2}'"; check "failures reach the user as SSE errors, never HTTP 5xx" $((1 - $?))
fi

if want_s outage; then
  say "4. provider outage: every LLM call fails, then the provider comes back"
  FAKE_FAILURE_RATE=1 api_up
  out=$(load outage --users 5 --turns 2); echo "   $out"
  echo "$out" | grep -q "ok 0/10"; check "no reply pretends to succeed" $?
  echo "$out" | grep -qE "provider_unavailable|service_busy"; check "users get provider_unavailable / service_busy" $?
  [ "$(ready)" = "200" ]; check "/health/ready stays 200 (the app itself is fine)" $?
  FAKE_FAILURE_RATE=0 api_up
  out=$(load outage-recovered --users 5 --turns 2); echo "   $out"
  echo "$out" | grep -q "ok 10/10"; check "replies work again once the provider is back" $?
fi

if want_s db; then
  say "5. database interruption: Postgres stopped for 15 s during traffic"
  api_up
  before=$(restarts)
  load db-outage --users 10 --turns 6 --ramp-s 5 > /tmp/faults-db.txt 2>&1 &
  pid=$!
  sleep 8; docker stop "$DB" >/dev/null; echo "   db stopped"
  sleep 3; echo "   /health/ready during the outage: $(ready)"
  sleep 12; docker start "$DB" >/dev/null; echo "   db started"
  wait $pid; echo "   $(cat /tmp/faults-db.txt)"
  grep -q "'http_500'" /tmp/faults-db.txt; check "an unreachable database is a 503, never a 500" $((1 - $?))
  # Replies whose final save failed are saved by the background retry (~1 minute at most).
  for _ in $(seq 1 30); do
    [ "$(sql "select count(*) from messages where status='streaming'")" = "0" ] && break; sleep 3
  done
  [ "$(sql "select count(*) from messages where status='streaming'")" = "0" ]
  check "no reply stays 'streaming' (which would block its chat) once the database is back" $?
  for _ in $(seq 1 30); do [ "$(ready)" = "200" ] && break; sleep 2; done
  [ "$(ready)" = "200" ]; check "/health/ready is 200 again without restarting the API" $?
  [ "$(restarts)" = "$before" ]; check "the API process did not restart or crash" $?
  out=$(load db-recovered --users 5 --turns 2); echo "   $out"
  echo "$out" | grep -q "ok 10/10"; check "new chats work after the database is back" $?
  stuck=$(sql "select count(*) from messages where status='streaming' and created_at < now() - interval '10 seconds'")
  echo "   replies still marked 'streaming': $stuck"
fi

if want_s abort; then
  say "6. interrupted streams: half the users close the connection mid-reply"
  FAKE_WORD_DELAY_MS=60 api_up
  out=$(load abort --users 10 --turns 3 --abort-rate 0.5); echo "   $out"
  sleep 3
  stuck=$(sql "select count(*) from messages where status='streaming'")
  cancelled=$(sql "select count(*) from messages where status='cancelled' and created_at > now() - interval '5 minutes'")
  echo "   cancelled replies saved: $cancelled, still streaming: $stuck"
  [ "$stuck" = "0" ]; check "every interrupted reply is finalised (none left 'streaming')" $?
  [ "${cancelled:-0}" -gt 0 ]; check "interrupted replies are stored as cancelled" $?
  FAKE_WORD_DELAY_MS=15 api_up
fi

if want_s restart; then
  say "7. API restart while replies are streaming"
  FAKE_WORD_DELAY_MS=150 api_up
  load restart-during --users 8 --turns 2 > /tmp/faults-restart.txt 2>&1 &
  pid=$!
  sleep 6; docker restart "$API" >/dev/null; echo "   api restarted"
  wait $pid; echo "   $(cat /tmp/faults-restart.txt)"
  FAKE_WORD_DELAY_MS=15 api_up
  stuck=$(sql "select count(*) from messages where status='streaming'")
  released=$(sql "select count(*) from messages where error_code='server_restarted'")
  echo "   released as server_restarted: $released, still streaming: $stuck"
  [ "$stuck" = "0" ]; check "no reply is left 'streaming' after the restart" $?
  out=$(load restart-recovered --users 5 --turns 2); echo "   $out"
  echo "$out" | grep -q "ok 10/10"; check "chats work after the restart" $?
fi

if want_s ingest; then
  say "8. large document ingestion during chat traffic"
  api_up
  out=$(load ingest-baseline --users 5 --turns 4); echo "   without ingestion: $out"
  # 1.8 MB: just under MAX_EXTRACTED_CHARS_KB (2,000,000 characters); bigger texts are refused on purpose.
  out=$(load ingest-during --users 5 --turns 4 --ingest-mb 1.8); echo "   during ingestion:  $out"
  echo "$out" | grep -q "'status': 'indexed'"; check "a 1.8 MB document is indexed while users chat" $?
  echo "$out" | grep -q "ok 20/20"; check "chat keeps working during ingestion" $?
  out=$(load ingest-too-big --users 1 --turns 1 --ingest-mb 3); echo "   over the limit:    $out"
  echo "$out" | grep -q "'status': 'failed'"; check "a text over the limit is refused, chat unaffected" $?
fi

say "done: $FAILURES failed check(s). Reports: docs/eval/perf/faults-*.json"
exit "$FAILURES"
