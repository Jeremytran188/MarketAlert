# Candle Close Alert — Application Development Plan

**Status:** Revised MVP specification — Oracle Cloud, WebSockets and multi-user hosting (8 December 2026)  
**Goal:** A centrally hosted, multi-user alternative to TradingView technical alerts that sends Discord notifications when a candle closes above or below a user-defined price.  
**Scope:** Market monitoring and notifications only; no automated trades or private trading-account access. Read-only data credentials may be needed for future providers.

## 1. Product overview

The application lets each registered user create price-level alerts from a web dashboard. A Python backend receives live candlestick data directly from supported exchanges or licensed data providers, evaluates only completed candles, and posts matching alerts to a Discord channel. Monitoring continues while the dashboard is closed, provided the Oracle Cloud backend is healthy and connected to the internet. Users do not need to leave their computers or browsers running.

The primary use case is manually identifying market structure levels on a TradingView chart and entering the same levels into the alert manager. A wick crossing a level must never trigger a candle-close alert. Paste or select the exchange-qualified symbol visible in TradingView, then choose a timeframe and price level. The app resolves that identifier to an exact provider market and monitors the provider directly. It does not connect to TradingView, read its charts, extract market data, or require a TradingView subscription. Use standard time-based candlesticks; synthetic candles (Heikin Ashi, Renko, etc.) are not supported. Manually verify the provider feed matches the chart before relying on alerts.

### Assumptions and defaults

- Multi-user from the first production release: one centrally hosted installation on Oracle Cloud Infrastructure (OCI), with private accounts, alerts and notification settings. Start with invite-only registration for a small group; open public registration only after security, licensing and capacity checks.
- Oracle Cloud hosts the entire application (React, FastAPI, PostgreSQL and continuous WebSocket worker). No Vercel, external cron scheduler, or routine REST polling for the initial crypto providers. Local Docker Compose is for development only.
- Multi-provider architecture from the first commit. Implement Binance Spot first; add Binance USDⓈ-M perpetuals and Bybit Spot/USDT linear perpetuals as the MVP release targets, contingent on provider access and live validation. Coinbase Spot, OKX and OANDA are later adapters. Never substitute one exchange, contract or price basis for another.
- Use a TradingView-style identifier as a convenience input only, not as a data source. The provider registry controls which markets are actually enabled. Last-trade candles are the initial price basis; mark/index and bid/ask/midpoint feeds require separate explicit support.
- Discord is the only notification destination in the MVP, using an individual incoming webhook supplied by each user in Settings. Public Binance/Bybit feeds do not require individual exchange API keys; do not collect unnecessary trading credentials. Future authenticated data providers may use user-supplied read-only data credentials where supported and permitted.
- Default alert is one-shot, with a choice of repeating crossing alerts or repeated close-condition alerts.
- Internal timestamps are UTC; dashboard uses a per-user timezone, default Australia/Brisbane.
- Aim for A$0 monthly service subscription using OCI Always Free resources where available, not unlimited or guaranteed free hosting. Cloud capacity, fair-use quotas, data licensing, public IP/storage/egress and regional provider access must be checked before deployment. Paid VPS fallback is optional and requires owner approval.

## 2. Functional requirements

### MVP

- [ ] Invite-based registration, login/logout, password change/reset, private accounts and account deletion.
- [ ] User-specific Discord webhook setup, encrypted storage, connection test, rotation and removal; no global production webhook.
- [ ] Authorize every private endpoint and background delivery by owner; provide an admin-only operational dashboard and per-user quotas.
- [ ] Deploy on OCI with HTTPS, persistent PostgreSQL, automatic restart and external health monitoring; alerts continue when users disconnect.

- [ ] Create, view, edit, pause, resume and delete alerts.
- [ ] Paste an exchange-qualified identifier such as `BINANCE:BTCUSDT.P`, or select provider, market type and instrument manually; choose a supported timeframe. Resolve and preview the exact source before saving.
- [ ] Support the Binance Spot, Binance USDⓈ-M perpetual, Bybit Spot and Bybit USDT perpetual adapters; expose only implemented, validated and accessible markets. Unsupported or ambiguous identifiers must fail explicitly.
- [ ] Display provider-native symbol, market type, price basis, candle alignment and data freshness. Never silently fall back to a different feed.
- [ ] Set a positive target price, condition, optional label and notification frequency.
- [ ] Support Close Below, Close Above, Crossing Down and Crossing Up.
- [ ] Evaluate only exchange-confirmed closed candles; ignore all intrabar updates for alert logic.
- [ ] Send Discord messages containing the alert label, symbol, market, timeframe, target, actual close and candle close time.
- [ ] Retain alerts and trigger history across backend restarts.
- [ ] Show market feed connection status, alert readiness, last closed candle and Discord delivery status.
- [ ] Reconnect automatically, recover missed candles and prevent duplicate trigger records.
- [ ] Provide a test Discord notification and an explicit retry action for failed deliveries.

### Out of scope for MVP

- TradingView drawing synchronization, automatic order placement, position sizing, exchange private API keys, Telegram, mobile app, and automated market structure detection.
- Full live charting, public API keys for third-party clients, billing, and unrestricted public signup.

## 3. Alert rules

Let `P` be the target price, `C` the current confirmed candle close, and `Prev` the immediately preceding confirmed close from the same provider, market, instrument, price basis, candle alignment and timeframe.

| Condition | Rule at candle close | Example at P = 95,000 |
|---|---|---|
| CLOSE_BELOW | C < P | C = 94,850 |
| CLOSE_ABOVE | C > P | C = 95,200 |
| CROSSING_DOWN | Prev >= P and C < P | Prev = 95,100; C = 94,850 |
| CROSSING_UP | Prev <= P and C > P | Prev = 94,900; C = 95,200 |

Exact equality does not trigger an alert. Open, high and low values are not used to determine a closing break. A candle that gaps through the level still qualifies for a crossing if the two confirmed closes satisfy the condition.

### Frequency and lifecycle

- **Once:** After the first qualifying candle, atomically record the event and mark the alert triggered. Discord delivery retries do not rearm it.
- **Recurring:** Evaluate each newly closed candle. For crossing conditions, a new crossing is required; for Close Above/Below, every qualifying closed candle can trigger.
- **Paused:** No new evaluations. Resume from the next eligible candle; never replay the paused period.
- **Edit/rearm:** Increment the alert revision, reset its activation timestamp and establish a fresh baseline. Keep the old history. Previously queued notifications refer to the old revision and are not new evaluations.
- **Activation:** The first eligible candle is the one whose exchange close time is strictly after activation (using the normalized exclusive candle boundary), including a candle that was already forming when the alert was created. Historical candles may seed `Prev`, but may not trigger an alert before activation.

Example: `BTCUSDT`, Binance Spot, 15m, Crossing Down, 95,000, Once. A wick at 94,700 with a close at 95,100 does not trigger. The next confirmed candle closing at 94,850 does trigger. A subsequent close at 94,600 does not trigger another crossing.

Use `Decimal` in Python and decimal strings in JSON and exact PostgreSQL NUMERIC columns for prices. Do not compare floating-point prices.

## 4. Technology stack

| Layer | Technology | Purpose |
|---|---|---|
| Frontend | React + TypeScript + Vite | Dashboard and alert management |
| Styling | Tailwind CSS or plain CSS | Responsive interface |
| Backend | Python 3.12+ / FastAPI | REST API and application lifecycle |
| Exchange connectivity | `websockets` + `httpx` | Persistent provider-specific WebSocket streams; REST for metadata, bootstrap and gap recovery |
| Database | PostgreSQL + SQLAlchemy async + asyncpg + Alembic | Durable configuration, events, outbox and migrations |
| Validation | Pydantic | API schemas and settings |
| Discord | Incoming webhooks + `httpx` | Notifications; no bot account needed |
| Testing | pytest, pytest-asyncio, Vitest | Rules, API, persistence and UI |
| Authentication | Argon2id + opaque server-side sessions | Secure accounts and revocable sessions |
| Secret storage | Authenticated encryption (AES-GCM) | Protect each user's webhook and future data-only credentials |
| Reverse proxy | Caddy | Static React hosting, same-origin API and automatic HTTPS |
| Deployment | OCI Ubuntu VM + Docker Compose | Always-on production services and reproducible development |

Pin and lock tested package versions during implementation. Run one API container and one separate async market-monitoring worker container in the MVP, plus a bounded async delivery pool inside the worker. Do not spawn monitors inside API replicas. Acquire a PostgreSQL advisory lock on a dedicated session before starting the singleton worker; shut down processing if the lock connection is lost. Scale only after designing stream ownership and fencing.

## 5. System architecture

```mermaid
flowchart TD
    U[Users on phone or computer] -->|HTTPS| R[Caddy reverse proxy on OCI]
    R --> F[React static dashboard]
    R -->|Same-origin REST API| A[FastAPI account and alert API]
    A --> DB[(PostgreSQL)]
    EX[Binance and Bybit public APIs] -->|Persistent WebSocket| M[Provider adapters and shared market manager]
    EX -->|REST recovery and metadata| M
    DB -->|Active alerts and configuration| M
    M -->|Confirmed closed candles| E[Alert engine]
    E -->|Atomic cursor events and outbox| DB
    DB --> N[Async Discord delivery pool]
    N -->|Owner-specific webhook| D1[User A Discord]
    N -->|Owner-specific webhook| D2[User B Discord]
    N -->|Delivery result| DB
```

All components except external providers/Discord/user devices run on the OCI VM. PostgreSQL and application containers use a private Docker network; only HTTPS/HTTP and restricted SSH are publicly reachable. No browser connection is needed for monitoring.

### Components

- **API service:** Authenticates users, validates and authorizes alert configuration, exposes own history, notification settings and safe health endpoints. Does not host persistent market streams.
- **Market data manager:** Shares one logical subscription per canonical `(provider, market_type, instrument_id, price_basis, candle_alignment, timeframe)` across all accounts for public feeds. Multiplex streams where the provider allows it. Keep private authenticated feeds separate by account/credential entitlement.
- **Provider registry and resolver:** Maps chart identifiers to exact verified markets; never requests data from TradingView.
- **Exchange adapter:** Normalizes closed candles, metadata and historical recovery, isolating provider-specific behavior.
- **Alert engine:** Evaluates only matching active alerts; writes cursor, immutable trigger records and notification outbox atomically with revision and ownership guards. Never makes network calls inside a transaction.
- **Notification pool:** Claims durable outbox rows, looks up each event's owner and destination revision, decrypts the intended webhook only for delivery, and posts asynchronously with rate limits and bounded concurrency.
- **Dashboard:** Same-origin requests to API; refresh status every few seconds while visible. Dashboard polling does not control or delay actual market monitoring.

### Multi-user synchronization

API mutations commit to PostgreSQL and issue a transactional `NOTIFY` with a non-secret change hint. The worker uses `LISTEN` to reconcile promptly and a periodic database reconciliation (e.g. every 5 seconds) to recover missed hints. This is configuration synchronization only, not market polling. On activation, establish per-alert baseline and replay eligible confirmed candles even if the shared stream cursor advanced before the worker observed the new configuration. Serialize subscription state and evaluation per stream; use short database transactions, indexed matching, revision/status guards, and connection pooling. Never block market receipt on Discord HTTP requests.

Shared subscriptions are reference-counted across users; pausing or deleting one account's alert cannot unsubscribe another user's active stream. A noisy account or failing webhook cannot block another user's notification delivery. Use bounded queues and fair scheduling; on overload expose degradation and recover from durable cursors instead of dropping final candles silently.

## 6. Multi-provider market data integration

### 6.1 Data-source policy and instrument mapping

Use official provider APIs, within their applicable terms, access restrictions and rate limits. TradingView is used manually for chart analysis only. Do not use unofficial TradingView WebSockets, `tvDatafeed`, scraping, browser automation, TradingView webhooks or any internal TradingView endpoints. The app is independent and does not promise exact price parity with a chart. The identifiers below are illustrative user inputs; validate mappings against current provider instrument metadata and verify the chart source manually.

| Example chart identifier | Provider / market | Native instrument | Planned availability |
|---|---|---|---|
| `BINANCE:BTCUSDT` | Binance Spot | `BTCUSDT` | Phase 1 |
| `BINANCE:BTCUSDT.P` | Binance USDⓈ-M perpetual | `BTCUSDT` | Phase 2 |
| `BYBIT:BTCUSDT` | Bybit Spot | `BTCUSDT` | Phase 2 |
| `BYBIT:BTCUSDT.P` | Bybit USDT linear perpetual | `BTCUSDT` | Phase 2 |
| `COINBASE:BTCUSD` | Coinbase Spot | `BTC-USD` | Later |
| `OKX:BTCUSDT` | OKX Spot | `BTC-USDT` | Later |
| `OKX:BTCUSDT.P` | OKX USDT swap | `BTC-USDT-SWAP` | Later |
| `OANDA:EURUSD` | OANDA FX | `EUR_USD` | Later; credentials, pricing basis and sessions must be verified |
| `OANDA:XAUUSD` | OANDA metals/CFD where available | `XAU_USD` | Later; account and region dependent |

Resolver algorithm:

1. Trim input, parse `PREFIX:INSTRUMENT`, normalize case for known providers and preserve meaningful suffixes such as `.P`. An unqualified `BTCUSDT` requires explicit provider and market selection.
2. Look up an explicit adapter-specific alias rule. Do not assume `.P` always means the same contract category or remove it globally. Never guess a quote currency, dated contract, index or venue.
3. Confirm that the native instrument is listed and trading/available using provider metadata. Check settlement currency, contract subtype, price basis, alignment, supported intervals and access. Cache metadata with a TTL and refresh on misses; distinguish invalid symbols from temporary provider errors.
4. Return the canonical market identity, capability status and display name. Show the mapping in the dashboard; require the user to confirm it before creation. Unknown, unavailable, disabled and ambiguous mappings return distinct validation errors.
5. Store the canonical resolved identity and the optional original chart identifier. Re-resolve on edits to market fields, but never silently change existing alerts when the alias table changes. Pause or mark degraded on delisting or changed provider semantics.

Canonical stream key: `(provider, market_type, instrument_id, price_basis, candle_alignment, timeframe)`. Examples: `binance/spot/BTCUSDT/last/UTC/15m` and `binance/usdm_perpetual/BTCUSDT/last/UTC/15m` are independent streams. Use native instrument identifiers, not chart aliases, for subscriptions and deduplication. Restrict the first release to standard last-trade candles and supported native UTC-aligned intervals (e.g. 1m, 5m, 15m, 1h, 4h); list actual support per adapter. Display timezone is independent of candle boundary alignment. Avoid synthetic/resampled bars until explicitly implemented and validated.

### 6.2 Adapter contract

Define a common interface and use an adapter registry rather than conditional provider logic in the alert engine. Conceptual Python contract (implementation can refine type names):

```python
from typing import Protocol, AsyncIterator

class MarketDataAdapter(Protocol):
    async def list_instruments(self, market_type: str) -> list[Instrument]: ...
    async def resolve(self, alias: str, timeframe: str) -> MarketSpec: ...
    def stream_closed_candles(self, market: MarketSpec) -> AsyncIterator[ClosedCandle]: ...
    async def fetch_closed_candles(self, market: MarketSpec,
                                   start_ms: int, end_ms: int) -> list[ClosedCandle]: ...
    async def server_time_ms(self) -> int: ...
    def next_expected_open_ms(self, market: MarketSpec, open_ms: int) -> int: ...
```

`MarketSpec` contains canonical stream fields, provider-native interval, session/calendar information and data transport capability. `ClosedCandle` contains the stream key, opening timestamp, exclusive closing boundary, Decimal OHLC values (volume optional), provider finality evidence and received timestamp. Normalize provider inclusive end timestamps to exclusive UTC boundaries; never use a local clock alone as proof of finality. Convert provider native timestamps/intervals and sort history before emitting it. Preserve source metadata for audit/debugging. Registry entries expose `enabled`, `implemented`, `supported_intervals`, `requires_data_credentials` and health; only enabled, verified adapters can create alerts. Prefer native confirmed candles; a provider without a finality flag needs a documented, tested boundary plus authoritative recovery/finalization strategy before activation.

### 6.3 Binance Spot (first implementation)

- WebSocket base: `wss://stream.binance.com:9443`.
- Example stream: `btcusdt@kline_15m` (lowercase symbol).
- REST bootstrap/recovery: `GET https://api.binance.com/api/v3/klines` with symbol, interval, startTime/endTime and limit as needed.
- Symbol metadata: `/api/v3/exchangeInfo`; exchange time: `/api/v3/time`.
- Suggested initial intervals: 1m, 3m, 5m, 15m, 30m, 1h, 4h, 1d (UTC-aligned Binance candles). Validate supported combinations.

A WebSocket kline event contains an object `k` with fields `x` (closed flag), `c` (close price), `t` (opening time), `T` (closing time), `s` (symbol), and `i` (interval). Evaluate only when `k.x` is true. Handle both raw and combined-stream event envelopes if using multiplexed streams.

```python
# Conceptual adapter example; not a full implementation.
def normalize_message(message):
    event = message.get("data", message)
    k = event.get("k")
    if not k or k.get("x") is not True:
        return None
    return ClosedCandle(
        provider="binance",
        market_type="spot",
        instrument_id=k["s"],
        price_basis="last",
        candle_alignment="UTC",
        timeframe=k["i"],
        open_time_ms=int(k["t"]),
        close_time_ms=int(k["T"]) + 1,  # exclusive boundary
        open=Decimal(k["o"]),
        high=Decimal(k["h"]),
        low=Decimal(k["l"]),
        close=Decimal(k["c"]),
        finality="exchange_closed_flag",
    )
```

### 6.4 Binance USDⓈ-M perpetuals (Phase 2)

- Use the USDⓈ-M futures market stream, not the spot stream. Current kline routing uses `wss://fstream.binance.com/market` (e.g. `/market/stream` for combined streams); Binance retired legacy unrouted endpoints in its 2026 migration. Verify endpoint and subscription syntax against the current official docs during implementation.
- Subscribe to `<symbol>@kline_<interval>` and require `k.x == true`; use `/fapi/v1/klines` for recovery and `/fapi/v1/exchangeInfo` for metadata, `/fapi/v1/time` for server time.
- Confirm the contract is perpetual and USDT-settled for this release. Last-trade candles only; mark-price and index-price series are separate future capabilities. Do not conflate continuous-contract or dated futures feeds with individual perpetuals.

### 6.5 Bybit Spot and USDT linear perpetuals (Phase 2)

- Use `wss://stream.bybit.com/v5/public/spot` or `/v5/public/linear` respectively, subject to the provider's applicable regional endpoint and availability. Subscribe to `kline.<interval>.<symbol>`; e.g. `kline.15.BTCUSDT`.
- Convert native intervals (`1`, `5`, `15`, `60`, `240`, etc.) to canonical timeframes. Require `confirm == true` on each kline entry; normalize `start`, inclusive `end` and `close` fields. A linear category also contains other contract types: verify USDT perpetual metadata rather than accepting any linear instrument.
- REST recovery: `/v5/market/kline`, metadata `/v5/market/instruments-info`, clock `/v5/market/time`. Pass the correct `category`, normalize reverse-ordered REST results, exclude still-forming bars and respect pagination and rate limits.

### 6.6 Stream lifecycle and reliability

1. On startup, restore active alerts, per-stream cursors and pending outbox rows.
2. Subscribe and buffer incoming closed candles while requesting REST history. Use confirmed historical candles only: exclude the currently forming candle using exchange server time and interval boundaries.
3. Seed the previous close from the candle preceding the first eligible candle. On restart, fetch all missing closed candles after the persisted cursor, paging as necessary. Merge with buffered events, sort and deduplicate by stream key and candle opening time.
4. Process strictly in chronological order. If a gap is detected, backfill before evaluating later candles; never infer a crossing across an unresolved gap.
5. In one transaction, persist the processed candle cursor, previous close, trigger records and outbox rows. If processing fails, leave the cursor unchanged so replay is safe.
6. Reconcile active subscriptions as alerts are created, paused, resumed or deleted. If a new alert joins an existing stream, establish its own eligible starting time and ensure no eligible close is lost during registration.
7. Respond to protocol heartbeat frames, reconnect with exponential backoff and jitter, and renew Binance spot connections before the documented 24-hour disconnect. Apply provider-specific heartbeat, renewal and subscription rules; isolate failures and rate budgets per provider. Reconcile on every reconnect. Respect connection/subscription and REST rate limits.
8. Periodically verify that each active stream is receiving expected closed candles according to its market calendar (24/7 for initial crypto markets; session/holiday-aware for later FX/CFDs); attempt REST recovery when the feed is stale. Mark unresolved gaps and disconnected streams visibly in the dashboard.

For recovered candles, evaluate eligible alerts that were active during the missed period; label Discord messages as delayed/recovered and include original close time. Skip candles older than the alert's activation time. If recovery cannot establish continuity, surface a degraded state and do not silently treat later data as contiguous. Use a bounded recovery batch size and page through history rather than silently truncating it.

### 6.7 Future market adapters (not enabled in the MVP)

| Provider | Integration approach | Special requirements |
|---|---|---|
| Coinbase Spot | Official Advanced Trade candle/trade streams and REST, or verified REST polling | Check native 5-minute candle stream constraints and finalization; do not assume arbitrary intervals or explicit close flags. |
| OKX Spot / USDT swaps | Official v5 candlestick channels and REST history | Require `confirm == "1"`; map native instrument IDs and UTC vs local-aligned intervals explicitly. |
| OANDA FX / metals | Official v20 instrument candles endpoint, poll for `complete == true` | Read-only market-data access token as permitted, bid/ask/midpoint, session alignment, weekend/holiday gaps and account-region instrument availability. Never expose credentials or implement orders. |
| Other markets | Official or licensed source only | Validate licensing, access, costs, timestamps, instrument identity and finality; no guarantee of free or live data. |

For each new provider, implement adapter contract, documented closure strategy, historical recovery, session-aware gap rules, metadata validation, and fixture-based contract tests. Compare manually sampled closed candles against the user's exact standard chart feed before enabling production alerts. If sources differ, flag the mismatch; never silently adjust the user's target or substitute another provider. Validate regional access from the intended deployment environment; do not bypass restrictions.

## 7. Database design

Use PostgreSQL for local development and production to avoid migration surprises. Use SQLAlchemy async and Alembic, UUID identifiers, UTC `timestamptz`, exact `NUMERIC` prices, explicit foreign keys and constrained lifecycle values.

| Table | Main fields |
|---|---|
| `users` | id, normalized_email, password_hash, role, status, timezone, created_at |
| `sessions` | id, user_id, hashed_token, expires_at, revoked_at, created_at |
| `invites` | id, token_hash, expires_at, used_at, issued_by |
| `discord_destinations` | id, user_id, encrypted_webhook, key_version, nonce, revision, status, last_test_at, last_test_result |
| `instruments` | provider, market_type, instrument_id, metadata, supported_intervals, status, refreshed_at |
| `alerts` | id, user_id, destination_id, provider, market_type, instrument_id, price_basis, candle_alignment, timeframe, chart_symbol, target_price, condition, frequency, label, status, revision, activated_at, created_at, updated_at, last_triggered_at |
| `stream_state` | canonical stream key, last_open_time_ms, last_close_time_ms, last_close, updated_at |
| `alert_events` | id, user_id, alert_id, alert_revision, immutable alert configuration snapshot, previous_close, actual_close, candle_open_time_ms, candle_close_time_ms, detected_at, recovered |
| `notification_outbox` | id, user_id, event_id, destination_id, destination_revision, status, attempt_count, next_attempt_at, lease_until, last_error, discord_message_id, created_at, delivered_at |
| `audit_log` | id, actor_id, action, object_type, object_id, timestamp, sanitized_metadata |

Constraints and isolation:

- Unique normalized email and hashed session token. One active Discord destination per user initially; schema permits multiple destinations later.
- Unique full canonical stream key on `stream_state`; public feed cursors are shared, not user-owned.
- Unique `(alert_id, alert_revision, candle_open_time_ms)` on events; unique `event_id` on outbox for the initial single destination per event. Use composite foreign keys `(user_id, alert_id)`, `(user_id, event_id)` and `(user_id, destination_id)` to enforce owner consistency in addition to API checks. Add supporting unique constraints on parent pairs.
- Every private query filters by the authenticated user, including history, retries, settings and deletion. Never trust a client-submitted user ID. Separate admin authorization and record admin actions; admins cannot read decrypted webhooks via UI.
- Alert status: `ACTIVE`, `PAUSED`, `TRIGGERED`, `DELETED`. Feed readiness: `INITIALIZING`, `LIVE`, `DEGRADED`, `OFFLINE`. Outbox: `PENDING`, `SENDING`, `RETRY`, `SENT`, `FAILED`, `CANCELLED`.
- Index active alerts by canonical stream key and status; index private history by `(user_id, detected_at)` and outbox by status/next attempt. Claim eligible outbox rows with `FOR UPDATE SKIP LOCKED`, commit the lease before sending, and reclaim expired leases. No long HTTP operation in a DB transaction.
- Default proposed pilot limits: 100 active alerts per account, 100 accounts in load testing, configurable global stream cap and rate limits. Limits are safeguards, not exchange subscription tiers or proven capacity. Start with a small invited group and expand after tests.
- Proposed retention: 90 days for trigger history and completed outbox rows, 30 days for operational logs; retain active state and unresolved deliveries. Make policy visible to users. Account deletion revokes sessions, stops alerts, cancels pending sends and deletes private records/secrets according to the documented retention/backups policy.
- Back up using `pg_dump` and test `pg_restore`; encrypt backups off the VM. Back up the encryption key separately under restricted access. Document recovery procedures.

## 8. REST API

Use prefix `/api/v1` and validated Pydantic request/response models. Return structured validation errors. All private endpoints require a valid session and ownership checks. Return 404 for inaccessible private object IDs; apply CSRF protection to state-changing cookie-authenticated requests. Return prices as strings and times as ISO 8601 UTC strings at the API boundary.

| Method | Route | Purpose |
|---|---|---|
| POST | `/auth/register` | Redeem invite and register |
| POST | `/auth/login` | Create secure session |
| POST | `/auth/logout` | Revoke current session |
| GET | `/me` | Own account and preferences |
| PATCH | `/me` | Update preferences |
| POST | `/auth/change-password` | Change password; revoke other sessions |
| POST | `/auth/reset/request` | Request reset; generic response |
| POST | `/auth/reset/confirm` | Redeem short-lived single-use reset token |
| DELETE | `/me` | Confirm account deletion |
| GET | `/settings/discord` | Masked destination metadata only |
| PUT | `/settings/discord` | Configure or rotate own webhook |
| DELETE | `/settings/discord` | Remove own destination and cancel pending deliveries |
| GET | `/admin/health` | Admin-only detailed service and capacity metrics |
| POST | `/admin/invites` | Admin-only invite generation |
| GET | `/providers` | Adapter availability, supported market types, capabilities and health |
| GET | `/markets` | Search validated instruments by provider, market type and query; paginated |
| POST | `/markets/resolve` | Resolve chart-style symbol or explicit provider/instrument fields plus timeframe; return canonical identity and status |
| GET | `/alerts` | List alerts, filter by status/symbol |
| POST | `/alerts` | Create and activate an alert |
| GET | `/alerts/{id}` | Get alert details and latest market state |
| PATCH | `/alerts/{id}` | Edit configuration; rearm with new revision |
| POST | `/alerts/{id}/pause` | Pause monitoring |
| POST | `/alerts/{id}/resume` | Resume a paused alert |
| POST | `/alerts/{id}/rearm` | Reactivate a triggered alert |
| DELETE | `/alerts/{id}` | Soft-delete an alert |
| GET | `/events` | Paginated trigger and delivery history |
| POST | `/events/{id}/retry` | Retry failed notification (not re-evaluate candle) |
| POST | `/notifications/test` | Send a test Discord message |
| GET | `/health` | Process, database, exchange feed and delivery health |

Example creation request:

```json
{
  "chart_symbol": "BINANCE:BTCUSDT.P",
  "provider": "binance",
  "market_type": "usdm_perpetual",
  "instrument_id": "BTCUSDT",
  "price_basis": "last",
  "candle_alignment": "UTC",
  "timeframe": "15m",
  "target_price": "95000",
  "condition": "CROSSING_DOWN",
  "frequency": "ONCE",
  "label": "BTC 15m market structure break"
}
```

The create request uses the canonical market fields returned by `/markets/resolve`; optional `chart_symbol` is for display and audit. The backend revalidates all fields and rejects a chart alias inconsistent with the canonical market. Use 422 for unsupported/ambiguous mappings and 503 for temporarily unavailable metadata, with structured error codes. Validate positive finite prices, supported symbol/market combinations, valid interval, allowed condition/frequency values and sensible label length. Reject unsupported markets rather than silently mapping them to spot. A successful create response does not imply the stream is ready; expose initialization separately.

## 9. Discord notification integration

### Setup

1. Create a Discord text channel, e.g. `#trading-alerts`.
2. Open **Edit Channel → Integrations → Webhooks → New Webhook** (requires Manage Webhooks permission or equivalent).
3. Name it `Trading Alerts` and copy the webhook URL.
4. Sign in to the application and paste the webhook URL in your own Settings → Discord form over HTTPS. The backend validates and encrypts it, and never returns the URL in responses. A user can replace or remove it without affecting anyone else.
5. Use **Send test notification** in the dashboard to confirm delivery to your own channel.
6. Configure the channel's Discord notification settings to receive push notifications if desired; webhook delivery alone does not guarantee a device notification.

Do not create a Discord bot application or request a bot token for this use case. The incoming webhook is enough to post messages. Treat its URL as a secret because anyone holding it may post to the channel. Restrict outbound destinations to the exact HTTPS Discord webhook endpoint, validate host/path and reject redirects, embedded credentials, custom ports, query strings and arbitrary URLs to prevent SSRF. Construct the outgoing URL from validated components; do not allow user-controlled outbound hosts. Encrypt per user with authenticated encryption, unique nonces and user/destination binding. Keep the versioned master key outside the database in a protected server secret file. Never log raw URLs or return them to clients.

### Example notification

> 🔴 **Confirmed Crossing Down**  
> Alert: BTC 15m market structure break  
> Market: Binance USDⓈ-M Perpetual · BTCUSDT (last trade)  
> Chart identifier: BINANCE:BTCUSDT.P  
> Timeframe: 15m  
> Target: 95,000 USDT  
> Previous close: 95,100 USDT  
> Candle close: 94,850 USDT  
> Close time: 13:15 AEST (example)  
> Event ID: evt_example  
> Status: Confirmed candle close

Include the actual timestamp with date and timezone, event ID, and a delayed/recovered indicator where applicable. Include the provider, market type, native instrument, price basis and optional user-entered chart identifier. No TradingView link or API is required. Use neutral alert terminology by default; the user may label a level as MSB or BOS, but the application does not claim to validate those patterns independently.

### Sending and retry policy

Use an asynchronous HTTP client and execute the webhook with `wait=true` to get a confirmation/message ID. Set `allowed_mentions: {"parse": []}` to avoid unintended pings. Optionally allow a single explicitly configured Discord user ID if a direct mention is desired. Do not send `@everyone` by default.

- Successful HTTP response: persist delivery status and returned message ID.
- HTTP 429: respect Discord's `Retry-After`/`retry_after` and rate-limit headers.
- HTTP 5xx or transient connection failure: retry with exponential backoff and jitter; use a configurable maximum attempt count (e.g. 8), then mark failed.
- Permanent 4xx errors (e.g. invalid/deleted webhook): mark failed, surface the error in the dashboard and allow manual retry after configuration is fixed.
- Persist retries in the outbox so they survive restarts. Reclaim abandoned `SENDING` rows using a lease timeout. Enforce per-webhook and global rate-limit buckets, bounded concurrency and fair scheduling across owners. Bind each queued delivery to its original destination ID/revision. On webhook rotation/removal, cancel pending old-revision deliveries rather than silently reroute; allow an explicit owner-authorized retry to the newly configured destination. An already in-flight HTTP request may complete. A deleted/disabled account cannot start new deliveries.
- Trigger records are deduplicated locally. Discord delivery is at-least-once on retry: a timeout/crash after Discord accepts a message can still cause a duplicate. Do not promise exactly-once delivery; include a stable event ID in messages.

## 10. Frontend design

### Dashboard

- Header: application name, per-provider connection state, last successful update, Discord status and **New Alert** button.
- Summary: active, paused, triggered and failed deliveries.
- Alert table: chart identifier, provider, market, native instrument, price basis, timeframe, condition, target, last confirmed close, frequency, status, readiness and action menu.
- Filters: provider, symbol, timeframe, alert status and market type.
- History table: event time, symbol, target, close, condition, recovery flag, delivery state and retry action.

### Create/edit alert dialog

Offer two entry modes: paste a TradingView-style symbol or search/select provider, market type and native instrument. Resolve on input or explicit lookup, show a mapping preview (e.g. `BINANCE:BTCUSDT.P` → Binance USDⓈ-M Perpetual · BTCUSDT · last trade · UTC), and require confirmation. Disable save for unsupported, unresolved or inaccessible markets; do not substitute another feed. Required alert fields: resolved market, timeframe, target price, condition and frequency. Optional label. Show a plain-language preview such as “Notify once when a Binance USDⓈ-M BTCUSDT perpetual 15-minute candle crosses below 95,000 at close.” Default to crossing down only if the user selects that direction; do not assume every alert is bearish.

### Settings

Provide registration/login, account settings and private dashboard routes. Display masked webhook configuration, replace/remove controls, test notification and last test result. Show enabled adapters, feed status, user timezone, alert quota and account deletion. The admin view shows aggregate service metrics, invites and account suspension, never webhook tokens. Public Binance/Bybit APIs need no credentials from users. Future user-supplied data-only tokens must be encrypted server-side, scoped to the owner and never returned by an API. No exchange trading permissions.

Use a responsive layout, keyboard-accessible forms, clear validation messages, loading/error states and text labels alongside status colours. A dark trading-dashboard theme is a proposed visual default.

## 11. Suggested repository structure

```text
candle-close-alert/
├── plan.md
├── README.md
├── .gitignore
├── .env.example
├── compose.yaml
├── Caddyfile
├── deploy/
│   ├── backup.sh
│   └── restore.md
├── backend/
│   ├── pyproject.toml
│   ├── Dockerfile
│   ├── alembic.ini
│   ├── migrations/
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── db.py
│   │   ├── models.py
│   │   ├── schemas.py
│   │   ├── security.py
│   │   ├── secrets.py
│   │   ├── api/
│   │   │   ├── auth.py
│   │   │   ├── settings.py
│   │   │   ├── admin.py
│   │   │   ├── alerts.py
│   │   │   ├── events.py
│   │   │   ├── markets.py
│   │   │   ├── providers.py
│   │   │   └── health.py
│   │   ├── providers/
│   │   │   ├── base.py
│   │   │   ├── registry.py
│   │   │   ├── resolver.py
│   │   │   ├── models.py
│   │   │   ├── binance_spot.py
│   │   │   ├── binance_usdm.py
│   │   │   └── bybit.py
│   │   ├── services/
│   │   │   ├── market_data.py
│   │   │   ├── alert_engine.py
│   │   │   ├── recovery.py
│   │   │   └── discord.py
│   │   └── workers/
│   │       ├── monitor.py
│   │       └── notifications.py
│   └── tests/
│       ├── unit/
│       └── integration/
└── frontend/
    ├── Dockerfile
    ├── package.json
    └── src/
        ├── api/
        ├── components/
        ├── pages/
        ├── hooks/
        ├── types/
        └── App.tsx
```

Example `.env.example` (placeholders only):

```dotenv
DATABASE_URL=postgresql+asyncpg://alerts:REPLACE_ME@db:5432/alerts
POSTGRES_PASSWORD=REPLACE_ME
APP_ORIGIN=https://alerts.example.com
WEBHOOK_ENCRYPTION_KEY_FILE=/run/secrets/webhook_key
REGISTRATION_MODE=invite_only
MAX_ACTIVE_ALERTS_PER_USER=100
APP_HOST=0.0.0.0
APP_PORT=8000
DISPLAY_TIMEZONE=Australia/Brisbane
LOG_LEVEL=INFO
MAX_NOTIFICATION_ATTEMPTS=8
# Enable only adapters implemented and validated in this deployment.
ENABLED_MARKETS=binance:spot
```

Never commit `.env`, keys, webhook URLs, private configuration or database files. Redact secrets from logs, errors and HTTP debug output. Bind development ports to loopback; production API/database ports are internal to Docker. Same-origin production deployment avoids cross-origin cookies; use a precise localhost allowlist only in development.

### Authentication and security baseline

- Use Argon2id password hashing with tested parameters, strong password requirements and generic login/reset responses. Issue random opaque session tokens, store only their hashes, rotate on login, expire and revoke on logout/password changes. Cookies: HttpOnly, Secure in production, SameSite=Lax, narrow path/domain; enforce CSRF tokens and origin checks for state-changing requests. Never store auth tokens in localStorage.
- Use invite-only onboarding initially. Admin issues expiring one-use invite tokens. Password recovery initially uses an operator-assisted identity verification process and expiring one-use reset tokens delivered securely; do not pretend email delivery exists until an email provider is configured. Rate-limit auth, invites, alert creation, market lookup and webhook testing; prevent account enumeration.
- Encrypt Discord webhooks using a reviewed cryptographic library, versioned key and authenticated encryption with owner-bound associated data. Restrict destination validation and outbound HTTP to Discord; redact secrets and avoid arbitrary URL fetching. Use dedicated DB roles, minimum permissions, parameterized queries and dependency/security scans.
- Enforce owner checks in all CRUD, event history, background jobs and notification routing. Require explicit admin roles; audit security-sensitive actions without secrets. Include a privacy notice, account deletion and retention policies before wider release.

## 12. Implementation milestones

### Phase 1 — Working alert pipeline

- [ ] Initialize backend project and environment configuration.
- [ ] Create a development-only Discord webhook and implement test delivery; production uses per-user encrypted destinations.
- [ ] Define normalized market/candle models, adapter protocol, registry and alias resolver; include a fake adapter for tests.
- [ ] Implement Binance Spot adapter and print normalized confirmed closed candles. Validate `BINANCE:BTCUSDT` mapping.
- [ ] Implement pure Decimal-based condition evaluation with tests.
- [ ] Run a single manually configured alert end-to-end using a simulated candle or a live test level.

**Exit criteria:** A wick update is ignored; a qualifying completed candle produces a Discord message. No dashboard required yet.

### Phase 2 — Durable alert service

- [ ] Add PostgreSQL models, migrations, repositories and REST endpoints; implement invite registration, sessions, ownership, encrypted Discord destinations and account deletion.
- [ ] Separate API and always-on worker; implement singleton lock, shared subscription manager and configuration reconciliation.
- [ ] Support multiple alerts and shared market subscriptions.
- [ ] Implement Binance USDⓈ-M perpetual and Bybit Spot/USDT linear perpetual adapters, metadata validation, alias mapping and contract tests.
- [ ] Add provider-level health, backoff and rate limits; isolate one provider failure from other streams. Enable markets only after verifying access and live candle finality.
- [ ] Implement revisions, one-shot/recurring behaviour and pause/resume.
- [ ] Add transactional event deduplication and persistent delivery outbox.
- [ ] Implement restart recovery, WebSocket reconnect, REST gap fill and health states.

**Exit criteria:** Alerts survive restarts, missed candles are processed in order, duplicate candle events do not create duplicate trigger records, and supported providers work through the same rule engine. Any regionally unavailable adapter remains disabled with its limitation documented.

### Phase 3 — React dashboard

- [ ] Scaffold React/TypeScript frontend.
- [ ] Build login/registration, private dashboard, admin invite/health view, alert editor, history and settings views, including chart-style symbol input, market resolver preview and explicit confirmation.
- [ ] Connect REST endpoints and implement polling (e.g. every 5 seconds when visible).
- [ ] Add form validation, lifecycle controls, error messages and feed/delivery indicators.

**Exit criteria:** User can create and manage all alerts from the dashboard without editing code, and verify Discord delivery.

### Phase 4 — Operational hardening and deployment

- [ ] Test stream disconnects, missed candles, duplicate messages, service restarts and Discord rate limits.
- [ ] Verify alerts against the matching TradingView market on representative closed candles.
- [ ] Add structured logging, stale-feed detection and backup/restore instructions.
- [ ] Package Docker Compose deployment for OCI with persistent PostgreSQL, Caddy HTTPS, restart policies and health checks.
- [ ] Validate provider access from chosen OCI region and review multi-user data-use permissions. Provision an eligible VM, configure DNS/firewall/secrets, and test deployment, recovery and external uptime monitoring.
- [ ] Measure close-to-webhook latency and run a simulated 100-account load test; verify isolation and fair delivery.
- [ ] Document installation, webhook setup, limitations and troubleshooting in README.
- [ ] Run an extended live observation test before relying on alerts for trading.

**Exit criteria:** Acceptance tests pass, known delivery limitations are documented, and backend can run independently of the browser.

### Phase 5 — Optional extensions

- [ ] Add Coinbase Spot, OKX Spot/USDT swaps and OANDA FX/metals as needed through the existing adapter contract, plus additional explicit mark/index price feeds and intervals if validated.
- [ ] Add multiple Discord channels and explicit optional user mentions.
- [ ] Add chart previews, alert groups and import/export.
- [ ] Add automated market structure detection only after defining unambiguous swing, MS, MSB, failed MSB and BOS rules and testing them against labelled examples.

## 13. Test and acceptance matrix

Use fake exchange and Discord adapters for repeatable automated tests. Perform live tests separately; do not require a real webhook secret in CI.

| Test | Expected result |
|---|---|
| Wick moves below level, candle still open | No event |
| Confirmed close is below level | Close Below triggers |
| Previous close above, current close below | Crossing Down triggers |
| Previous close below, current close below | Crossing Down does not trigger |
| Previous close below, current close above | Crossing Up triggers |
| Close exactly equals target | No trigger |
| First candle received without previous close | Crossing waits for baseline/recovery |
| Historical candle before activation | No event |
| Duplicate confirmed candle | One event maximum per alert revision/candle |
| Out-of-order candle or missing interval | Reconcile gap before evaluation |
| Multiple alerts for same stream | One subscription, independent evaluations |
| Chart aliases resolving to same canonical market | Share one subscription |
| `BINANCE:BTCUSDT` vs `BINANCE:BTCUSDT.P` | Different stream keys, no cross-market evaluation |
| Binance vs Bybit perpetual with same native symbol | Separate subscriptions and state |
| Unknown chart prefix / ambiguous suffix / disabled provider | Explicit resolution error; no fallback |
| Chart identifier conflicts with submitted canonical fields | Reject creation |
| Binance `x=false` / Bybit `confirm=false` | No trigger |
| Bybit `confirm=true` / Binance `x=true` | Same rule-engine semantics after normalization |
| Inclusive provider close timestamp | Converted to exclusive boundary; activation and recovery are consistent |
| Provider metadata temporarily unavailable | Show unavailable state; do not guess mapping |
| One provider disconnects | Other providers continue monitoring |
| Unsupported candle basis/alignment | Reject, do not substitute last-trade/UTC |
| Future session-aware adapter encounters scheduled closure | No false missing-candle incident; recover actual gaps only |
| Recurring Close Below, consecutive qualifying closes | One event per qualifying candle |
| One-shot alert, further qualifying candles | No new event until rearmed |
| Pause, resume or edit while processing | No stale-revision or paused-period events |
| Backend restart after event commit | Outbox resumes; event is not recreated |
| Disconnection with qualifying missed candle | Recovered event labelled delayed |
| Discord returns 429 | Respect retry delay |
| Discord webhook invalid | Delivery failure visible; no endless retries |
| Discord request times out after acceptance | Possible duplicate delivery documented; event ID remains stable |
| Browser closed or personal computer powered off, OCI healthy | Monitoring continues |
| User A attempts to read/edit/retry User B alert or event | No data or mutation; access denied |
| Two accounts share identical market and interval | One public subscription, independently routed events |
| User rotates webhook with pending deliveries | Old revision cancelled; no silent reroute |
| Malicious webhook host, redirect or private IP URL | Rejected; no outbound request to arbitrary destination |
| Worker loses lock or restarts | Stops old processing; resumes safely from durable cursor |
| Logout, CSRF, expired session, or account deletion | Access revoked or mutation rejected as applicable |
| Admin views destination settings | No plaintext webhook returned |
| Simultaneous notification burst | Bounded queue, rate-limit handling and fairness across users |
| VM reboot or Docker restart | Services restart, persistent state restored, missed candles recovered |
| Unsupported symbol/market/interval | Validation error, no silent fallback |
| Secret in error or logs | Redacted; URL not exposed in frontend |

## 14. Oracle Cloud deployment and ongoing operation

### 14.1 Chosen hosting model

Host React, FastAPI, PostgreSQL and the continuous async Python worker on **one OCI Ubuntu VM**, managed with Docker Compose. No Vercel, Supabase or cron-job.org required. A browser or phone is only a control interface. The VM is responsible for WebSocket connections and Discord delivery around the clock. Single VM is an MVP cost/simplicity tradeoff, not high availability.

| Component | Hosting / cost assumption |
|---|---|
| OCI Compute | Always Free eligible instance, if available within tenancy limits |
| PostgreSQL | Self-hosted container and persistent volume; no DB subscription |
| React / Caddy / FastAPI / worker | Same VM; open-source software |
| Public crypto data | No API key or per-request fee for supported public endpoints, subject to terms and limits |
| Discord incoming webhooks | No separate bot subscription, rate limits apply |
| DNS / domain / backups / egress | Check actual cost; domain may be paid unless a suitable free hostname is available |
| Total | Target A$0 recurring service subscription; not guaranteed |

OCI Always Free resources are generally limited to the tenancy home region; available shapes and allocations can change. Oracle documents idle compute reclamation and possible capacity shortages. Do not artificially inflate usage to avoid reclamation. Use a suitable ARM Ampere A1 instance if available and dependencies support arm64; consider an eligible x86 shape only if it can handle the stack. Verify current console allowances, persistent volume and IP costs, and avoid creating trial-only/paid resources by mistake. If upgraded to paid service, use budgets/alerts (not hard spending caps) and review every paid resource. No automatic paid failover.

Before selecting the region, check lawful provider access, public API reachability and market data terms from the VM itself. A public endpoint being free or technically shareable does not automatically authorize redistribution or a multi-user service. Review each provider's terms for derived alert messages and any displayed prices; obtain permission/license where needed before inviting users. Never route around geographic or account restrictions. If a provider is unavailable, disable it visibly. If free hosting fails or is reclaimed, restore to another eligible VM or an owner-approved paid VPS using the same Compose files.

### 14.2 Provision and secure the VM

1. Create OCI account and choose an appropriate home region after checking access and capacity. Launch an Always Free eligible Ubuntu LTS VM with SSH public-key authentication. Prefer a small A1 configuration that fits verified allowances; test memory/CPU headroom before admitting users.
2. Create VCN/public subnet, necessary routing, and network security rules. Restrict TCP 22 to administrator IP where practical, allow TCP 80/443 for HTTPS and certificate renewal, block public PostgreSQL (5432) and FastAPI (8000). Mirror rules in host firewall; verify externally. Allow required outbound DNS, NTP and HTTPS/WSS to providers/Discord. Use key-only SSH, non-root administration and OS security updates.
3. Assign an appropriate reachable address and configure a stable DNS name. Use a domain or free hostname you control; check costs and renewal. Caddy obtains and renews certificates when DNS and ingress are correctly configured. Do not accept user logins over plaintext HTTP.
4. Install Docker Engine and the Compose plugin from official instructions for Ubuntu and the VM architecture. Configure Docker to start at boot. Build multi-architecture-compatible images; pin and test dependencies.
5. Clone the repository with a read-only deploy credential if private. Create server-only `.env` and secret files with restricted permissions; generate unique DB password and webhook encryption key. Never send these to the frontend. Configure `APP_ORIGIN`, supported providers, quotas and backup destination.
6. Start the database, run migrations and start services. Example commands (after the corresponding Compose services are implemented):

```bash
sudo systemctl enable --now docker
docker compose up -d db
docker compose run --rm api alembic upgrade head
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 worker
```

### 14.3 Compose design

| Service | Responsibility | Persistence / ports |
|---|---|---|
| `caddy` | Serve built React SPA, reverse-proxy `/api/*` to API, HTTPS | Caddy certificate/data volumes; host 80/443 |
| `api` | Authentication, private alert management, settings and health | Internal 8000 only |
| `worker` | Singleton continuous asyncio market streams + alert engine + delivery pool | No public ports |
| `db` | PostgreSQL | Persistent named volume; internal 5432 only |

Build frontend in a multi-stage image, copying static assets to Caddy. Route API before SPA fallback. Use `restart: unless-stopped` for services, dependency health checks and graceful shutdown. Run migrations as a one-off deployment job, not concurrently in each container. Ensure resource limits and log rotation; never use `docker compose down -v` for normal deployment. API and worker must retry DB startup safely. Compose is not an orchestrator that automatically restarts an unhealthy but still-running process: add a watchdog/service check for stalled workers, and externally monitor health and notify the operator. Ensure restart behavior is tested, not assumed.

### 14.4 Operational reliability and backup

- Monitor a sanitized external uptime endpoint and a worker heartbeat stored in PostgreSQL. Expose detailed feed freshness, unresolved gaps, per-provider reconnects and outbox age to admins. Use an independent health notification channel if possible; a dead server cannot notify via its own worker.
- Track CPU, RAM, disk, DB connections, subscription count and provider/Discord rate limit headroom. Rotate logs, cap retention, and apply admission limits rather than letting a small free VM run out of resources.
- Schedule daily encrypted PostgreSQL backups using a VM systemd timer or cron (backups only, not alert monitoring); copy to an independent approved storage location. Proposed recovery point: 24 hours; recovery time target: 2 hours after replacement host is available. Test restore monthly and before major upgrades. Store encryption key securely and separately; backup deletion/retention policy must be disclosed.
- On release, backup, build images, run migrations once, restart services, verify worker lock/heartbeat, test notification and confirm live provider feeds. Document rollback and migration compatibility. Use a restricted deployment account. Pilot users should be told about maintenance interruptions.
- An outage may produce delayed recovered alerts; it cannot retrospectively send alerts on time. No SLA on free compute. Do not assume a free tier can support unrestricted users.

### 14.5 Alert latency and scalability targets

WebSocket-first, not one-minute polling. Measure `candle_close_boundary`, `exchange_event_received_at`, `event_committed_at`, `delivery_started_at` and `discord_ack_at` (plus provider event timestamp when available). Synchronize VM clock using NTP. Measure end-to-end latency to Discord acknowledgement separately from phone push notifications, which the app cannot guarantee.

| Metric | Proposed pilot target (not measured) |
|---|---|
| Rule evaluation | p95 under 10 ms for typical matching batches, excluding network/database |
| Final event received to Discord acknowledgement | p95 under 1 second under normal pilot load, excluding rate-limit retry |
| Binance close boundary to Discord acknowledgement | p95 under 3 seconds under normal healthy connectivity; feed delay may exceed target |
| Bybit / other feeds | Measure separately; provider final-event timing varies and can exceed Binance target |
| Concurrent pilot capacity | Test 100 accounts / up to 10,000 alerts on shared and distinct streams; admit only tested sustainable capacity |
| Trigger deduplication | Zero duplicate event records for same alert revision/candle; Discord delivery may still duplicate |
| Recovery | Recover eligible missed candles in order; mark delays and unresolved gaps |

Run synthetic tests for 100 users, shared streams, distinct symbols, simultaneous close bursts, Discord throttling and restart. Record p50/p95/p99 latency, event completeness, queue age and memory/CPU. Benchmark on actual chosen OCI shape; simulated Discord and exchange tests do not demonstrate live service latency. Separately run a live soak test of at least 48 hours to cover reconnection/renewal. Reduce limits or upgrade only with owner approval if targets are not achievable. One Discord request per qualifying event can become the bottleneck during bursts; use fairness, bounded concurrency and retry scheduling without delaying candle ingestion. No per-alert subscription fee, but resource and API limits apply.

## 15. Definition of done

- [ ] User can paste a supported chart-style identifier or choose the exact provider market, confirm the mapping, set price/timeframe/condition and create an alert from the dashboard.
- [ ] Binance Spot, Binance USDⓈ-M perpetuals and Bybit Spot/USDT perpetuals share the same adapter contract and evaluation engine; each is tested before enabling, or explicitly disabled if inaccessible.
- [ ] No TradingView data extraction or unsupported provider fallback is implemented.
- [ ] No unfinished candle or wick-only crossing triggers an alert.
- [ ] Discord receives correctly formatted notifications for qualifying closed candles.
- [ ] Trigger history and active configuration survive restart.
- [ ] Duplicate trigger records are prevented; delayed delivery and delivery failures are visible.
- [ ] Market connection and recovery states are observable.
- [ ] Each user can register via invite, log in, manage only their own alerts and configure their own Discord webhook; cross-account tests pass.
- [ ] Webhook secrets are encrypted, masked, never exposed or committed; malicious destinations rejected.
- [ ] Oracle Cloud production deployment passes HTTPS, firewall, persistence, automatic reboot, backup/restore and computer-off tests.
- [ ] Measure latency and sustainable account/stream limits on OCI; document actual cost, provider access and licensing before wider release.
- [ ] Automated tests and a live smoke test pass, and README explains how to operate the app.

## 16. Official technical references

- [OCI Always Free resources and idle reclamation](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)
- [OCI Free Tier FAQ](https://www.oracle.com/cloud/free/faq/)
- [OCI Compute instances](https://docs.oracle.com/en-us/iaas/Content/Compute/Concepts/computeoverview.htm)
- [Docker Engine installation on Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Compose documentation](https://docs.docker.com/compose/)
- [Caddy automatic HTTPS](https://caddyserver.com/docs/automatic-https)
- [PostgreSQL backup and restore](https://www.postgresql.org/docs/current/backup.html)
- [OWASP authentication guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html)
- [OWASP SSRF prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html)

- [Binance Spot WebSocket streams](https://github.com/binance/binance-spot-api-docs/blob/master/web-socket-streams.md)
- [Binance Spot REST API](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md)
- [Binance USDⓈ-M futures kline streams](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Kline-Candlestick-Streams) (Phase 2; recheck current endpoint when implementing)
- [Binance 2026 USDⓈ-M WebSocket migration](https://www.binance.com/en/support/announcement/detail/ebf9b0aa9eca4ff3804eef6fb09ba32a)
- [Bybit v5 kline WebSocket](https://bybit-exchange.github.io/docs/v5/websocket/public/kline)
- [Bybit v5 REST kline](https://bybit-exchange.github.io/docs/v5/market/kline)
- [Bybit v5 instrument metadata](https://bybit-exchange.github.io/docs/v5/market/instrument)
- [Coinbase Advanced Trade WebSocket feeds](https://help.coinbase.com/en/developer-platform/websocket-feeds/advanced-trade) (later)
- [OKX v5 API documentation](https://www.okx.com/docs-v5/en/) (later)
- [OANDA v20 developer documentation](https://developer.oanda.com/rest-live-v20/introduction/) (later)
- [TradingView terms and data-use restrictions](https://www.tradingview.com/policies/)
- [Discord incoming webhooks](https://github.com/discord/discord-api-docs/blob/main/developers/platform/webhooks.mdx)
- [Discord webhook resource](https://github.com/discord/discord-api-docs/blob/main/developers/resources/webhook.mdx)
- [Discord rate limits](https://github.com/discord/discord-api-docs/blob/main/developers/topics/rate-limits.mdx)
- [FastAPI lifespan events](https://fastapi.tiangolo.com/advanced/events/)
- [FastAPI SQL databases](https://fastapi.tiangolo.com/tutorial/sql-databases/)

This document is an implementation plan, not a running application. Oracle Cloud has not been provisioned; availability, eligibility, actual costs, data-use permissions and latency remain to be verified. The selected design hosts all services on OCI, uses PostgreSQL, Caddy, invite-only onboarding and per-user Discord webhooks; these are implementation defaults, not existing infrastructure. No Vercel or polling scheduler is required. Multi-provider support is staged: Binance Spot first, Binance USDⓈ-M and Bybit next, and Coinbase/OKX/OANDA later. The chart identifier examples are mapping proposals, not proof of price parity or access. Exchange access, actual Discord delivery and live matching with TradingView have not yet been tested. No trading execution is included.
