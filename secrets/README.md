# Secrets for the production stack (docker-compose.prod.yml)

Files in this folder are mounted into the containers as Docker secrets (`/run/secrets/...`). They are
git-ignored: only this README is committed.

| File | What | Create with |
|---|---|---|
| `groq_api_key` | the GroqCloud API key | paste it: `printf '%s' 'gsk_...' > secrets/groq_api_key` |
| `postgres_password` | the database password (used by Postgres and the API) | `scripts/prod-init.sh` generates a random one |

Keep the files readable only by you (`chmod 600 secrets/*` on Linux). Never commit them, never put them in
`.env` or `deploy/production.env`. To rotate a key: replace the file, then `scripts/deploy.sh` (see
docs/operations.md).
