# Operations runbook

For a production stack set up as in `docs/deployment.md`. Commands are run in the repository folder, with
bash (Git Bash on Windows). `C` below is short for:

```bash
C="docker compose -p ai-assistant-prod --env-file deploy/production.env -f docker-compose.yml -f docker-compose.prod.yml"
```

## Everyday

| Task | Command |
|---|---|
| What is running? | `scripts/deploy.sh --status` |
| Is it healthy? | Admin → Operations, or `$C exec api python -m app.doctor` |
| Follow the API log | `$C logs -f --tail 100 api` |
| Upgrade to the latest code | `git pull && scripts/deploy.sh` |
| Undo the last upgrade | `scripts/deploy.sh --rollback` |
| Back up now | `scripts/backup.sh manual` |
| Stop / start everything | `$C stop` / `$C start` (data is kept) |

**Health endpoints:**
- `/health/live`: the process is up.
- `/health/ready`: database reachable and provider configured; also reports the embedder and ingestion.
  It is 503 when not ready.

Containers restart by themselves (`restart: unless-stopped`) and come back when Docker or the server
restarts.

## Monitoring: what to look at

Admin → Operations (V6 step 2) shows the last hour, day, week or month:
- P50/P95/P99 of time to first token and of whole replies;
- error, retry and fallback rates;
- the busiest minute;
- estimated cost per successful reply;
- per-route API latency;
- each model's remaining quota.

| Sign | Meaning | Action |
|---|---|---|
| Chat error rate above a few % | provider trouble or quota | check the error codes on the same page; see the incidents below |
| Fallback rate rising | the default model is often rate limited | expected near the free-tier limit; consider a paid plan or the daily token limit |
| A model "paused" in the quota table | out of quota, or 3 failures in a row | wait for the time shown; the other model answers meanwhile |
| P95 first token above ~5 s | many people at once (the reranker queues) or a slow provider | `docs/eval/performance.md` → remaining bottleneck |
| Memory (bottom of the quota card) near 2 GB | unusual: step 3 keeps it ~0.7–1 GB | check `RERANK_CONCURRENCY` is 1; restart the API |

Logs are JSON lines (structlog). One `chat.turn_finished` line per reply carries the `request_id` and the
retrieval trace. The same `request_id` is in the response header `X-Request-ID`, so a user's report can be
matched to its line. Docker keeps 5 × 10 MB of logs per container.

## Incidents

### The AI provider is down or rate limited

- **Users see** "The AI service is busy" (`provider_rate_limited`), "temporarily unavailable" or "All AI
  models are busy" (`service_busy`). The rest of the app works.
- **Automatic handling:** retries; the fallback model (`models.toml [routes]`); a model out of quota is
  skipped until its reset (decision #92).
- **Check:**
  - Admin → Operations → quota and errors;
  - https://groqstatus.com;
  - `$C exec api python -m app.doctor --live` (makes one small request).
- **If the daily request quota is used up:** wait for the reset shown, set a per-user daily token limit
  (Admin → Settings), or move to a paid plan.

### The database is unreachable

- **Users see** 503 "The database is temporarily unavailable". `/health/ready` is 503.
- **The app recovers by itself** when the database is back: no restart is needed. A reply that was
  finishing during the outage is saved by a background retry within about a minute (fault test 5,
  `docs/eval/performance.md`).
- **Check:**
  - `$C ps db`;
  - `$C logs --tail 50 db`;
  - disk space: `df -h`, and `docker system df`.
- **Start it:** `$C up -d db`.

### The disk is full

- **Symptoms:** uploads refused (`UPLOADS_MIN_FREE_MB` guard); the database stops accepting writes.
- **Free space:**
  - `docker system prune` (stopped containers, dangling images);
  - delete old version images: `docker image ls ai-assistant-api`, then
    `docker image rm ai-assistant-api:<old>`. Keep the current and previous version;
  - move old backups off the machine.
- The database itself: `$C exec db psql -U assistant -d assistant -c "select pg_size_pretty(pg_database_size('assistant'))"`.

### A deploy failed

`deploy.sh` has already started the previous version again and printed the result. Then:
1. Read the reason: `$C logs --tail 100 api`. Typical causes: a startup check, a failing migration, or a
   missing secret.
2. If the failed version **ran a migration** (the log shows "Running upgrade"), restore the pre-deploy
   backup it names:
   `scripts/restore.sh backups/ai-assistant-prod/<time>-pre-deploy-<version> --yes`.
3. Fix, commit, and `scripts/deploy.sh` again.

### Replies stay "streaming" / a chat says a reply is in progress

- After a crash or a long database outage, replies left half-finished are released automatically:
  - on the next API start (`server_restarted`);
  - after `STALE_STREAM_AFTER_S` (5 minutes).
- If you can't wait, restart the API: `$C restart api`.

## Backups

- **When:** automatically before every deploy and rollback (owner decision: no schedule). Run
  `scripts/backup.sh <reason>` any time, e.g. before bulk changes in Admin.
- **What:** `backups/<project>/<UTC time>-<reason>/` with:
  - `assistant.dump`: the whole database, pg_dump custom format;
  - `uploads.tar.gz`: uploaded documents and attachments;
  - `manifest.txt`: version, migration revision, row counts;
  - `SHA256SUMS`.

  Secrets are **not** in backups: keep a copy of `secrets/` somewhere safe yourself.
- **Copy them off the machine:** a backup on the same disk doesn't survive losing that disk. For example:

  ```bash
  rsync -a backups/ you@other-machine:assistant-backups/      # Linux / macOS / Git Bash with rsync
  scp -r backups/ai-assistant-prod/<folder> you@other-machine:   # one backup
  ```

  On Windows, copying the `backups` folder to OneDrive or an external drive works too.
- **Housekeeping:** backups are never deleted automatically. Delete old folders by hand. Keep at least
  the last few before deploys.

## Restore a backup

```bash
scripts/restore.sh backups/ai-assistant-prod/<folder>          # only checks the backup (checksums, manifest)
scripts/restore.sh backups/ai-assistant-prod/<folder> --yes    # REPLACES the current data
```

It stops the app (the database stays up), recreates the database from the dump, restores the files, then
starts the app. Newer migrations are applied on start. Restoring a backup made by a *newer* version than
the running code isn't supported: deploy that version first.

**Tested:** `scripts/backup-restore-test.sh` builds a throw-away stack, fills it, backs it up, destroys it,
restores into an empty stack and compares:
- row counts;
- search results;
- an uploaded file's checksum;
- a customer's login and chat.

It also proves that a broken release is rolled back automatically. Results: `docs/v6-acceptance.md`.

**Moving to a new server:**
1. Set up the new server with `docs/deployment.md` steps 1–3.
2. Copy `secrets/` and the backup folder across.
3. `scripts/deploy.sh`, then `scripts/restore.sh <folder> --yes`.

## Rotate a secret

- **Groq API key:**
  1. Create a new key in the Groq console.
  2. `printf '%s' 'gsk_new' > secrets/groq_api_key`.
  3. `scripts/deploy.sh` (or `$C up -d --force-recreate api eval-worker`).
  4. Delete the old key in the console.
- **Database password:**
  1. Pick a new one and apply it in Postgres first:
     `$C exec db psql -U assistant -d postgres -c "ALTER USER assistant PASSWORD '<new>'"`.
  2. Write the same value to `secrets/postgres_password`.
  3. `$C up -d --force-recreate api eval-worker`.

## Users and access

- **Add an admin:**
  - `$C exec api python -m app.cli create-admin --email someone@example.com`; or
  - list an existing account's e-mail in `ADMIN_EMAILS` and redeploy; or
  - Admin → Users.
- **Lock someone out:** Admin → Users → disable (their sessions end at once).
- **Delete a customer's data on request:**
  - their memories: Admin → Memory → delete for this account (audited; `docs/v5-security.md`);
  - their chats: they can delete them in the app.

  There is **no one-click full account deletion** yet (a known limit, `docs/v6-acceptance.md`). Disable the
  account and remove the rest with SQL if a request requires it.
- Admin actions are recorded in Admin → Audit log.
