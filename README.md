# MarketAlert

MarketAlert monitors confirmed candle closes and sends matching alerts to each account’s Discord webhook. The React dashboard controls alerts. A dedicated FastAPI/Python worker connects to exchange WebSockets, recovers missing closes through exchange REST endpoints, and persists triggers and delivery attempts in PostgreSQL. The worker keeps monitoring when you close the dashboard.

## Run locally

You need Docker Engine and Docker Compose v2.24.4 or newer. From the project root, copy `.env.example` to `.env`. Generate two different random hexadecimal passwords. Put the application password in `POSTGRES_PASSWORD` and `DATABASE_URL`, and the admin password in `POSTGRES_ADMIN_PASSWORD` and `MIGRATION_DATABASE_URL`. PostgreSQL sets up the restricted application role on the first start of its empty volume. Set the webhook secret before starting the services.

```bash
mkdir -p .secrets
openssl rand -base64 32 > .secrets/webhook_key
chmod 600 .secrets/webhook_key
```

The API and worker run as UID/GID 10001. On Linux, give that group read access to the mounted secret while keeping the file inaccessible to other users. For example, run `sudo chgrp 10001 .secrets/webhook_key` and `chmod 640 .secrets/webhook_key`. Confirm the key mount is readable from the containers on your platform. To generate a key in PowerShell, use Python’s standard library.

```powershell
New-Item -ItemType Directory -Force .secrets | Out-Null
python -c "import base64, pathlib, secrets; pathlib.Path('.secrets/webhook_key').write_bytes(base64.b64encode(secrets.token_bytes(32)))"
```

Start the database, apply the migration, then start the application:

```bash
docker compose up -d db
docker compose run --rm --build migrate
docker compose up -d --build
docker compose exec api python -m app.cli create-admin you@example.com
```

Open **http://localhost:8080** and sign in with the administrator account. In **Administration**, generate an invite for each pilot user and share it securely. For a lost password, verify the user’s identity through your established process and generate an expiring reset code with `docker compose exec api python -m app.cli issue-reset user@example.com`. Deliver the code privately. The sign-in page accepts it under **Forgot password? → I have a reset code**.

Market adapters start disabled. Set `ENABLED_MARKETS=binance:spot` in `.env` to enable Binance Spot once you have verified access and candle semantics. Recreate the API and worker after changing the setting. The available identifiers are:

| Setting | Chart input example | Candle source |
| --- | --- | --- |
| `binance:spot` | `BINANCE:BTCUSDT` | Binance Spot |
| `binance:usdm_perpetual` | `BINANCE:BTCUSDT.P` | Binance USDⓈ-M USDT perpetual |
| `bybit:spot` | `BYBIT:BTCUSDT` | Bybit Spot |
| `bybit:usdt_perpetual` | `BYBIT:BTCUSDT.P` | Bybit USDT linear perpetual |

All four use native last-trade UTC candles at 1m, 3m, 5m, 15m, 30m, 1h, 4h and 1d. Coin listing and contract type are verified using exchange metadata. Compare representative closes against the exact standard candle source you use for analysis before enabling a feed. The application uses the [Binance Spot stream](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md), the routed [Binance futures stream](https://developers.binance.me/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Important-WebSocket-Change-Notice), and [Bybit public klines](https://bybit-exchange.github.io/docs/v5/websocket/public/kline).

## Create and deliver alerts

1. Create an incoming webhook in your Discord channel under **Edit Channel → Integrations → Webhooks**.
2. Open **Settings**, save the webhook and select **Send test**. The saved URL is encrypted and the dashboard shows a masked value.
3. Select **New alert**. Paste an exchange-qualified chart identifier or select a provider, market and native instrument. Set the timeframe, resolve the market and confirm the displayed source.
4. Enter a positive decimal price and choose a condition and frequency. A one-shot alert stops after its first match. A recurring crossing needs two immediately consecutive closes on the required sides of the target. Closing exactly at the target never triggers.
5. Use **History** to see triggers, recovered candles and delivery outcomes. After correcting a webhook, use **Retry delivery** to queue a failed or cancelled event for the current destination.

Creating, resuming, editing or rearming starts a new eligibility window. Earlier closes can establish a baseline. A closed candle after activation can trigger even if the candle started forming before the alert was saved. Closing prices are handled as decimal strings. Time displays use the account timezone, default Australia/Brisbane.

## Deploy to OCI

Use a VM you control. Before admitting users, confirm the VM’s cost and capacity, exchange access from its region, and permission for multi-user market-data use. For Ubuntu, install Docker Engine and Compose from [Docker’s Ubuntu installation guide](https://docs.docker.com/engine/install/ubuntu/). Allow inbound TCP 80 and 443, and restrict SSH to administrator addresses. The production override also maps UDP 443 for HTTP/3. Leave PostgreSQL and the API off the public interface.

If you have a hostname, point its DNS record at the VM and set `APP_ORIGIN=https://alerts.example.com` and `CADDY_SITE=alerts.example.com` in the server’s `.env`. To serve HTTPS on a public IPv4 address, set both variables to `https://YOUR_PUBLIC_IP`, set `CADDY_TLS_MODE=marketalert_public_ip_tls`, and set `CADDY_DEFAULT_SNI` to the bare public IP. Caddy requests and renews a short-lived IP certificate. The default SNI value also lets Caddy select that certificate for clients connecting directly to the IP without sending a hostname. [Let’s Encrypt IP certificates](https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability)

Protect the environment file, password and webhook key. Keep the database password URL-safe or URL-encode it in `DATABASE_URL`. Set `COMPOSE_FILE` when deploying and operating the production stack.

```bash
export COMPOSE_FILE=compose.yaml:compose.oci.yaml
sudo systemctl enable --now docker
docker compose up -d db
docker compose run --rm --build migrate
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 worker
curl --fail https://alerts.example.com/api/v1/health
```

Set an independent HTTPS uptime monitor to request `/api/v1/health` and notify the operator after consecutive failures. The endpoint returns degraded status for a stale worker heartbeat, degraded feeds or an outbox older than five minutes. Detailed streams, reconnects and delivery counts are in **Administration**. The worker periodically verifies its advisory-lock connection and exits on loss or failed heartbeat so Compose can restart it. Provider disconnections recover from durable cursors; Discord retries use durable leases.

Schedule `deploy/backup.sh` daily with your VM’s timer. Set `BACKUP_DIRECTORY` and `BACKUP_AGE_RECIPIENT` and copy the encrypted backups to independent storage. Keep the age private key and versioned webhook key file separately. See [restore instructions](deploy/restore.md) for the restore drill. To rotate the master key, keep each version in the mounted file as `version:base64key`, set `WEBHOOK_KEY_VERSION` to the new version, and restart both services. Replace stored webhooks before retiring their old key versions, and retain the versions required by backups.

## Verify and troubleshoot

- **Market disabled or unavailable.** Check `ENABLED_MARKETS`, provider status, regional access and instrument metadata. Keep an inaccessible market disabled. A degraded stream waits for missing candles and reports the gap.
- **No notification.** Check the alert’s readiness, its last closed candle and the History tab. Verify the exact market and timezone. An invalid webhook produces a visible failure; Discord can accept a message even when the request times out, so retries can duplicate a Discord message. The event ID stays the same.
- **Worker restart or outage.** A recovered trigger carries the original close time and is marked delayed. One VM is a single point of failure. An outage delays notifications, and missing or deleted exchange history can stop continuity until the alert is rearmed deliberately.
- **History and account data.** Delivered and cancelled history is retained for 90 days by default; unresolved deliveries are retained for retry. Account deletion removes the active account, sessions, alerts, webhook and private history. Previously generated encrypted backups expire according to the operator’s retention schedule.
- **Pilot release.** Test HTTPS and firewall exposure, provider access, real Discord delivery, VM reboot, backup restoration and browser-off monitoring. Measure service latency and safe account/stream limits on the actual VM and observe live feeds for at least 48 hours before relying on them. Free-tier capacity and actual costs depend on the tenancy and region.

### Automated checks

```bash
cd backend
python -m pip install -r requirements-dev.lock
# Use an isolated PostgreSQL server and a role that can create temporary databases.
export TEST_DATABASE_URL=postgresql+asyncpg://tester:password@localhost:5432/postgres
python -m pytest -q

cd ../frontend
npm ci
npm test
npm run build
```

The PostgreSQL tests create and remove randomly named temporary databases and use fixture exchange and Discord responses. The API and frontend can also be developed without rebuilding images. Run `uvicorn app.main:app --port 8000` from `backend` with the database, encryption key and `APP_ORIGIN=http://localhost:5173` configured, then `npm run dev` from `frontend`. Use the URL `http://localhost:5173`.

To run the optional pilot-scale simulation, set `RUN_PILOT_BENCHMARK=1` and run `python -m pytest -q -s tests/test_pilot_load.py` from `backend`. It reports 100-account event completeness, first-wave owner fairness, PostgreSQL candle transaction percentiles and mock delivery percentiles. Those results exclude live feed and Discord latency.
