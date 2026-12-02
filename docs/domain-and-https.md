# Domain name and HTTPS (for later)

Owner decision (2026-12-02): **no domain for now**. The app runs over plain HTTP on `WEB_PORT`, which is fine
on this machine or a private network. This page records everything needed to switch on HTTPS later, when
the app is on a server that other people reach over the internet.

**Why HTTPS matters there:** without it, passwords and session cookies travel unencrypted. Browsers also
mark the site "Not secure". The app is ready: an optional **Caddy** container (profile `https` in
`docker-compose.prod.yml`) gets a free certificate from Let's Encrypt and renews it by itself.

**What you need:**
1. A server with a public IP address (any VM or VPS).
2. Ports **80 and 443** open to the internet. Let's Encrypt checks the name over port 80.
3. A domain name that points at that IP.

Verified so far: Caddy and the HTTPS settings work locally with `DOMAIN=localhost`, using Caddy's own local
certificate (see `docs/v6-acceptance.md`). **A real Let's Encrypt certificate has not been tested yet**,
because there is no domain.

## 1. Get a name (free options first)

| Option | Cost | Looks like | How |
|---|---|---|---|
| **sslip.io** or **nip.io** | free, no account | `203-0-113-5.sslip.io` | Nothing to register: the name contains the server's IP and always resolves to it. Fine for a demo; you can't choose a nicer name, and the name changes if the IP changes. |
| **DuckDNS** (duckdns.org) | free, sign in with GitHub/Google | `mybusiness.duckdns.org` | Create a subdomain, type the server's IP into it. |
| **FreeDNS** (freedns.afraid.org) | free, account | `mybusiness.mooo.com` | Choose one of their shared domains, add an `A` record with the server's IP. |
| **Your own domain** | about $10–15 a year | `chat.mybusiness.com` | Buy from a registrar (e.g. Cloudflare Registrar, Porkbun, Namecheap), then add an `A` record (and `AAAA` for IPv6) pointing at the server. |

For a real business, use your own domain: free services can disappear or rate-limit, and customers trust
a recognisable name. Let's Encrypt limits certificates per registered domain, so very popular shared
domains (like duckdns.org) sometimes hit those limits.

Check that the name points at your server before continuing:

```bash
nslookup chat.mybusiness.com        # must show the server's public IP
```

## 2. Open the ports

- **Cloud firewall:** in your provider's console (Oracle "security list", AWS "security group", Hetzner
  "firewall"), allow TCP **80** and **443** from anywhere.
- **Server firewall**, e.g. Ubuntu with ufw: `sudo ufw allow 80,443/tcp`.
- **Close** the plain-HTTP app port (`WEB_PORT`, e.g. 8080) to the outside. Step 3 binds it to localhost.

## 3. Switch on HTTPS

Edit `deploy/production.env`:

```bash
COMPOSE_PROFILES=https                    # starts the Caddy container
DOMAIN=chat.mybusiness.com                # the name from step 1, without https://
PUBLIC_URL=https://chat.mybusiness.com    # what people type in the browser
COOKIE_SECURE=true                        # session cookies only over HTTPS
WEB_BIND=127.0.0.1                        # plain HTTP only reachable through Caddy
```

Then deploy:

```bash
scripts/deploy.sh
```

The API refuses to start if these don't fit together: for example `PUBLIC_URL` is https but `COOKIE_SECURE`
is false (`app/core/prodcheck.py`). Caddy requests the certificate on its first start; this takes a few
seconds. Watch it with:

```bash
docker compose -p ai-assistant-prod --env-file deploy/production.env \
  -f docker-compose.yml -f docker-compose.prod.yml logs -f caddy
```

Open `https://chat.mybusiness.com`. The browser should show a padlock, and plain `http://` should redirect
to `https://`.

## 4. If it doesn't work

| Symptom | Likely cause |
|---|---|
| Caddy log: "challenge failed" or "timeout during connect" | Port 80 isn't reachable from the internet (cloud firewall), or the name doesn't point at this server yet (DNS changes can take up to an hour) |
| Caddy log: "too many certificates" | A Let's Encrypt rate limit on a shared domain: use your own domain, or wait |
| Login works over http but not https ("Request origin not allowed") | `PUBLIC_URL` doesn't exactly match the address in the browser (scheme, name, no trailing slash) |
| You are logged out on every page | `COOKIE_SECURE=true` while still using `http://` |

**Certificates and renewal:** Caddy keeps its certificates in the `caddy_data` volume and renews them before
they expire. Don't delete that volume, or Caddy has to request new ones.
