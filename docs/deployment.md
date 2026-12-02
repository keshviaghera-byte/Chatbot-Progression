# Deployment

How to run the app as a production service, from a blank machine. The **same steps** work on this Windows
laptop and on any Linux VM or VPS with Docker (x86-64 or ARM64, e.g. Oracle Cloud Always Free or a 4 GB
VPS). Owner decision (2026-12-02): the app is **deploy-ready but not deployed** yet. The steps were
rehearsed on this machine from a fresh clone (`docs/v6-acceptance.md`).

Day-to-day operation (upgrades, backups, incidents) is in **`docs/operations.md`**. HTTPS and a domain name
are in **`docs/domain-and-https.md`**.

## What runs

| Container | What | Memory limit |
|---|---|---|
| `db` | PostgreSQL 16 + pgvector: accounts, chats, documents, vectors, settings | (shared) |
| `api` | FastAPI backend: chat, retrieval with embedder and reranker, tools, memory; runs migrations on start | 2 GB |
| `eval-worker` | evaluations started in Admin → Evaluations (its own memory, so it never slows chat) | 2 GB |
| `web` | nginx: the React UI, and `/api` proxied on the same origin | small |
| `caddy` | optional HTTPS front (profile `https`) | small |

`docker-compose.yml` defines the stack. `docker-compose.prod.yml` adds the production differences:
- secrets from files;
- the startup checks;
- versioned images;
- no published database port;
- log rotation;
- optional HTTPS.

## Requirements

- **Docker Engine with Compose v2.24 or newer.** Docker Desktop on Windows/macOS. On Linux:
  `curl -fsSL https://get.docker.com | sh`, then `sudo usermod -aG docker $USER` and log in again.
- **git and bash.** On Windows, Git for Windows includes "Git Bash": run the scripts there.
- **4 GB RAM** is the comfortable minimum: the API's peak is ~0.7–1 GB under load after V6 step 3, and the
  evaluation worker is only busy during evaluations. Plus **10 GB disk** for images, data and backups.
- A **GroqCloud API key** (https://console.groq.com/keys). The free tier works. Check
  `docs/providers.md` for its limits.
- Optional: a domain name for HTTPS (`docs/domain-and-https.md`).

## Steps

### 1. Install Docker and get the code

```bash
git clone https://github.com/keshviaghera-byte/Chatbot-Progression.git
cd Chatbot-Progression
```

### 2. Create the settings and secrets

```bash
scripts/prod-init.sh
```

This creates, and never overwrites:
- `deploy/production.env`: settings, no secrets.
- `secrets/postgres_password`: a random 32-character password.
- `secrets/groq_api_key`: from `GROQ_API_KEY` or a hidden prompt.

All three are git-ignored, and the secret files are readable only by you (see `secrets/README.md`).

### 3. Edit `deploy/production.env`

The important lines:

| Setting | Set to |
|---|---|
| `COMPOSE_PROJECT_NAME` | keep `ai-assistant-prod` (keeps its data apart from a development stack on the same machine) |
| `WEB_PORT`, `WEB_BIND` | the port people open (default 8080); `0.0.0.0` = reachable from other machines |
| `PUBLIC_URL` | the address people type, e.g. `http://203.0.113.5:8080`; leave empty for localhost only |
| `ADMIN_EMAILS` | optional: accounts that are always admins (they're created with the CLI in step 5, not on the sign-up page) |
| `BUSINESS_NAME`, `SUPPORT_CONTACT` | first values for Admin → Settings |

### 4. Deploy

```bash
scripts/deploy.sh
```

It builds images tagged with the git commit, backs up first if a database already exists, starts
everything, and waits until `/health/ready` is OK. The API applies database migrations itself on start.

The API **refuses to start** with unsafe settings and says which ones:
- a development or short database password;
- a missing API key;
- `PROVIDER=fake`;
- `LOG_CONTENT=true`;
- `PUBLIC_URL` that doesn't fit `ALLOWED_ORIGINS` / `COOKIE_SECURE`.

See `app/core/prodcheck.py`.

### 5. First admin and a check

1. Create the first admin with the CLI. It asks for the password. E-mails listed in `ADMIN_EMAILS` can
   only be created this way, not on the sign-up page:

   ```bash
   docker compose -p ai-assistant-prod --env-file deploy/production.env \
     -f docker-compose.yml -f docker-compose.prod.yml exec api python -m app.cli create-admin --email you@example.com
   ```

   Then sign in at `http://localhost:8080` (or your `PUBLIC_URL`).

2. Admin → Knowledge base: upload your documents. Admin → Settings: business name, instructions, tools,
   memory.
3. Ask a question in a chat. Admin → Operations should show the call, its latency and the model quota.
4. `scripts/deploy.sh --status` shows the running version and container health.

### 6. Open the port (servers only)

Allow `WEB_PORT` in the cloud firewall and on the server (`sudo ufw allow 8080/tcp`). For the internet at
large, use HTTPS instead (`docs/domain-and-https.md`) and keep `WEB_PORT` closed.

## Configuration per environment

| Environment | Files | Provider | Notes |
|---|---|---|---|
| Development | `.env`, `docker-compose.yml` (+ `docker-compose.dev.yml` for hot reload) | Groq | `scripts/dev.ps1` / `dev.sh` |
| Tests | `docker-compose.yml` profile `test` | fake | `dev test` |
| Browser tests | `docker-compose.e2e.yml` (own project, data thrown away) | fake | `dev e2e` |
| Load and fault tests | `docker-compose.load.yml` (own project) | fake with real timing | `dev load`, `scripts/fault-tests.sh` |
| **Production** | `deploy/production.env` + `secrets/` + `docker-compose.prod.yml` | Groq | `scripts/deploy.sh`; `PRODUCTION_CHECKS=true` |

Production never reads the developer's `.env`. Settings in `deploy/production.env` only **seed** the runtime
settings. After the first start, most behaviour is changed in Admin → Settings and stored in the database
(`docs/v2-architecture.md`).

## Secrets

- Stored as files in `secrets/` and mounted as Docker secrets at `/run/secrets/`. The app reads
  `/run/secrets/<setting name>`: `groq_api_key`, `database_password`. Postgres reads
  `POSTGRES_PASSWORD_FILE`.
- An environment variable with the same name still wins. Don't set one in production.
- Never in git, images or logs. The logs are scanned in the security run (`docs/v6-security.md`).
- Rotation is covered in `docs/operations.md` → "Rotate a secret".

## Database migrations

- The API runs `alembic upgrade head` on every start (`backend/docker-entrypoint.sh`). There is one API
  process, so only one migration runs at a time.
- A failing migration stops the API from starting, so `deploy.sh` sees it as unhealthy and rolls back.
- **Downgrades are not used.** If a new version changed the database and has to be undone, restore the
  backup taken just before the deploy (`docs/operations.md` → "Restore a backup"). `deploy.sh` prints the
  exact command.
- Check the current revision:
  `docker compose ... exec api alembic current`.

## Architectures

The images build from multi-architecture bases: `python:3.12-slim`, `node:22-alpine`, `nginx:alpine`,
`pgvector/pgvector:pg16` and `caddy` all publish amd64 and arm64. The Python dependencies, including
onnxruntime and fastembed, have arm64 wheels. The arm64 API image was built and imported under emulation
on 2026-12-02 (`docs/v6-acceptance.md`). It has not yet been **run** on real ARM hardware.

## Limits of this setup

- **One server, one API process.** Rate limits, the model quota tracker and request metrics live in that
  process (decisions #8, #92, #93). More API processes would need a shared store first.
- The database runs on the same machine. Backups are the only copy unless you copy them elsewhere
  (`docs/operations.md`).
- Capacity measured on the development laptop is ~1.2 chat turns per second; the Groq free tier allows
  ~3–4 turns per minute per model (`docs/eval/performance.md`). The provider, not the server, is the limit.
- This is a modest, documented single-server deployment, **not** a claim of public-production readiness
  (roadmap §38).
