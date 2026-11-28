# Running and sharing the app

## 1. Give someone their own copy (recommended)
They need [Docker Desktop](https://docs.docker.com/get-docker/) and, for real AI replies, a free GroqCloud API key ([console.groq.com/keys](https://console.groq.com/keys)).

```sh
git clone <this repository> && cd <folder>
./scripts/setup.sh          # macOS / Linux / Git Bash
.\scripts\setup.ps1         # Windows PowerShell
```
The script:
1. Checks Docker.
2. Creates `.env` with a random database password.
3. Asks for the API key. Pressing Enter starts the app with simulated replies instead.
4. Builds and starts the containers.
5. Waits until they are healthy.
6. Runs the self-check.

It ends with the URL to open (default http://localhost:8080).

Each copy has its own database, files, accounts and API key. Nothing is shared between installs.

**Then create the admin account** (V2): put your email in `ADMIN_EMAILS` in `.env`, run `scripts/dev.sh up` (or `.\scripts\dev.ps1 up`), then `scripts/dev.sh create-admin you@example.com`. It asks for a password. Sign in, open **Admin**, upload your company documents and fill in the business name, support contact and instructions under Settings. The self-check fails until an admin exists.

## 2. Let people on your network use your running app
The web container listens on all network interfaces on `WEB_PORT` (default 8080).

1. Find your computer's address. On Windows run `ipconfig` and look for the IPv4 address, e.g. `192.168.1.23`.
2. Others open `http://192.168.1.23:8080`.
3. If they can't connect, allow the port through the firewall. On Windows, run this in an **admin** PowerShell:
   ```powershell
   New-NetFirewallRule -DisplayName "AI Assistant 8080" -Direction Inbound -Protocol TCP -LocalPort 8080 -Action Allow -Profile Private
   ```
4. Each person registers their own account and only sees their own conversations and files.

Things to know:
- **Shared quota:** everyone uses *your* Groq key and its free-tier limit (about 8000 tokens/min in total). With several active users, expect "busy, try again" messages.
- **Open registration:** anyone who can reach the URL can create an account. Only share on networks you trust, or close sign-up in **Admin → Settings → Access & limits** once everyone has an account. A daily token limit per customer can be set there too.
- **What leaves your computer:** messages, and the relevant parts of company documents and customer files, are sent to Groq to generate answers. Files themselves stay in the `uploads` volume. Customers see this in a privacy notice before their first attachment.
- **No encryption:** traffic is plain HTTP on the local network.

## 3. Putting it on the internet
Don't expose port 8080 directly. Put it behind HTTPS, then set `COOKIE_SECURE=true` in `.env` and run `docker compose up -d`. Options:
- **A tunnel** (no open ports, quickest for a demo): Cloudflare Tunnel or ngrok pointed at `http://localhost:8080`.
- **A reverse proxy** with automatic certificates, such as Caddy, on a server you control.

Before doing this, consider V6 items: account controls, abuse and rate limits per IP, backups and monitoring.

### Licence obligation when others use it (AGPL-3.0)
The project is licensed under the AGPL-3.0 (`LICENSE`) because V2 reads PDFs with PyMuPDF, which is AGPL. Sharing on your own network for a demo is fine. **If you offer the app to other people over a network** (LAN or internet), the AGPL requires that those users can get the complete source code of the version they use:
- [ ] The repository is public (or the source is otherwise downloadable), under the AGPL-3.0, including your changes.
- [ ] `SOURCE_URL` in `.env` points to that source. The chat footer then shows a "Source code (AGPL-3.0)" link, and the self-check warns while it is empty.
- [ ] No closed-source modifications run on the shared instance.

If you ever need a private or commercial deployment, replace PyMuPDF with a permissively licensed PDF library first (it's used only inside the extraction subprocess, `docs/v2-architecture.md` §7.2).

## Everyday operations
| Task | Command |
|---|---|
| Status | `docker compose ps` |
| Health and self-check | `./scripts/setup.sh --check` (or `.\scripts\setup.ps1 -Check`) |
| Self-check including a real AI call | `docker compose exec api python -m app.doctor --live` |
| Logs | `docker compose logs -f api` |
| Update after pulling new code | `./scripts/setup.sh` (rebuilds, migrates, re-checks) |
| Stop / start | `docker compose stop` / `docker compose start` |
| Remove everything **including data** | `docker compose down -v` (deletes the database **and** all uploaded files) |

### Backups: the database and the uploaded files, together
Since V2 the data lives in **two** volumes: `pgdata` (accounts, chats, documents' text, chunks and vectors) and `uploads` (the stored files). Back up both at the same time; a database restored without its files shows documents as "file missing".

```sh
# Back up (run from the project folder; writes backup.sql and uploads.tgz there)
docker compose exec -T db pg_dump -U assistant assistant > backup.sql
docker run --rm -v ai-assistant_uploads:/data:ro -v "${PWD}:/backup" alpine:3.20 tar czf /backup/uploads.tgz -C /data .

# Restore (stops the API so nothing writes meanwhile)
docker compose stop api
docker compose exec -T db psql -U assistant assistant < backup.sql
docker run --rm -v ai-assistant_uploads:/data -v "${PWD}:/backup" alpine:3.20 sh -c "rm -rf /data/* && tar xzf /backup/uploads.tgz -C /data"
docker compose start api
```

- The volume name starts with the compose project name (`ai-assistant_` by default); `docker volume ls` shows yours.
- In Git Bash on Windows, prefix the `docker run` lines with `MSYS_NO_PATHCONV=1`, or Git Bash rewrites the container paths.
- Restore the SQL into an **empty** database (a fresh install, or after `docker compose down -v` and `up`); restoring over existing data produces duplicate-key errors.
- File ownership is preserved, so the API (user 10001) can read the restored files.

**Memory:** the API container is limited to 2 GB (`mem_limit`): the embedding model, and during a model switch two models, live in memory. Give Docker Desktop at least 4 GB.

**Starting automatically:** every container uses `restart: unless-stopped`, so the app comes back whenever Docker starts. To have Docker start when you log in, enable *Docker Desktop → Settings → General → "Start Docker Desktop when you sign in"*.

**If your `.env` password and the database disagree:** the database password is fixed when the volume is first created. If you delete `.env` and run setup again, the new random password will not match the existing data. Either restore the old `POSTGRES_PASSWORD`, or reset with `docker compose down -v`, which **deletes all data**.
