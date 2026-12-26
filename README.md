# PulseEngine

**A distributed double-entry money ledger built on Python 3.14, FastAPI, PostgreSQL 16, Redis 7, Celery, and an optional React console — engineered so balances never drift, retries never double-charge, and crashes never drop webhooks.**

[![CI](https://github.com/priyanshunawaldev/pulse-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/priyanshunawaldev/pulse-engine/actions/workflows/ci.yml)
![Python 3.14](https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Coverage 93.08%](https://img.shields.io/badge/Coverage-93.08%25-brightgreen)
![License: MIT](https://img.shields.io/badge/License-MIT-lightgrey)

[Quickstart](#quickstart) · [How It Works](#how-it-works) · [Benchmarks](#measured-load-tests--zero-drift-audit) · [Postmortem](#honest-postmortem) · [API](#api-endpoints)

---

![PulseEngine Transactions Composer](docs/console-transactions.png)

*Live React console (`/app/transactions`): `BigInt` 4-decimal Double-Entry Journal Composer enforcing `Net Sum === 0.0000` with pinned `idempotency_key` replay/regeneration controls and `COMPLETED` / `REVERSED` ledger rows.*

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/console-audit-drawer.png"><img src="docs/console-audit-drawer.png" alt="Ledger Audit Trail Drawer" /></a>
      <br />
      <sub><strong>Immutable Account Audit Drawer</strong> (<code>/app/accounts</code>): chronological <code>DEBIT</code>/<code>CREDIT</code> ledger entries with running balance snapshots across transfers and reversals.</sub>
    </td>
    <td width="50%" valign="top">
      <a href="docs/console-webhooks.png"><img src="docs/console-webhooks.png" alt="Webhooks &amp; DLQ Inspector" /></a>
      <br />
      <sub><strong>Transactional Outbox &amp; DLQ Inspector</strong> (<code>/app/webhooks</code>): Celery delivery tracking with 3 retry attempts and automatic Dead-Letter Queue (<code>DLQ</code>) transitions.</sub>
    </td>
  </tr>
</table>

---

## How It Works

```mermaid
flowchart LR
    Client["App / Web Console"] --> API["FastAPI API"]
    API --> Redis["Redis 7<br/>(rate limits, locks, queue)"]
    API --> PG["PostgreSQL 16<br/>(accounts, entries, outbox)"]
    Redis --> Worker["Celery Worker<br/>(leased webhooks)"]
    Beat["Celery Beat<br/>(30s relay + nightly audit)"] --> PG
    Worker --> Hook["Webhook Receiver"]
```

| Invariant | How It's Enforced | Failure Mode Prevented |
|---|---|---|
| **Double-Entry Zero-Sum** | `NUMERIC(18, 4)` fixed-point decimals, `sum(entries) == 0`, non-negative balance guard, and append-only entries fixed by mirror reversals | Floating-point rounding drift, unbalanced moves, negative balances, edited history |
| **DB-Backed Idempotency** | `INSERT ... ON CONFLICT DO NOTHING` + SHA-256 request hash; `200` cached replay, `409` in-flight duplicate, `422` payload mismatch on transfers (`409` on reversals) | Double charges from client retries, concurrent duplicates, or key reuse |
| **Ordered Locking + Fail-Open** | Account UUIDs locked in ascending order; Redis locks acquired outside DB transactions with fallback to PostgreSQL `SELECT ... FOR UPDATE` row locks | Cross-account deadlocks (`A → B` vs `B → A`), pool pinning, or downtime during Redis outages |
| **Transactional Outbox + Lease/DLQ** | Pending webhook rows inserted in the same commit as the payment; 60s worker lease, `X-PulseEngine-Signature: sha256=<hex>`, retries (`5s`, `30s`, `120s`) on `408`/`429`/`5xx`, `FOR UPDATE SKIP LOCKED` 30s Beat relay, permanent `4xx` to `DLQ` | Dropped alerts on mid-crash, duplicate worker claims, or stuck `PROCESSING` rows |
| **Audit-Only Reconciliation** | Daily Celery Beat job at `02:00 UTC` checks `account.balance` against `initial_balance + SUM(entries)` and logs `MATCHED` or `DISCREPANCY_ALERT` audit rows | Silent ledger drift or unapproved automated balance edits |

---

## Quickstart

Requires [Docker](https://docs.docker.com/get-docker/) with Docker Compose. `.env.example` is preconfigured with Docker service hostnames (`postgres`, `redis`) and matching local defaults so you can boot immediately.

### Step 1: Clone & create `.env`

```bash
git clone https://github.com/priyanshunawaldev/pulse-engine.git
cd pulse-engine
cp .env.example .env
```

Before deploying outside local testing, generate fresh secrets and update `SECRET_KEY`, `ADMIN_API_KEY`, `WEBHOOK_SECRET`, and matching `POSTGRES_PASSWORD` / `DATABASE_URL` values in `.env`:

```bash
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48)); print('ADMIN_API_KEY=' + secrets.token_urlsafe(32)); print('WEBHOOK_SECRET=' + secrets.token_urlsafe(32))"
```

### Step 2: Start the Docker Compose stack

```bash
docker compose up --build -d
```

Starts 6 services: `api` (FastAPI on `:8000`), `frontend` (React console on `:3000`), `postgres` (PostgreSQL 16), `redis` (Redis 7), `celery-worker` (webhook dispatcher), and `celery-beat` (outbox relay + nightly audit). Interactive API docs run at `http://localhost:8000/docs`.

### Step 3: Verify readiness

```bash
curl -i http://localhost:8000/health/ready
```

### 60-Second API Walkthrough

Run these commands after `/health/ready` returns `200 OK` (reads `ADMIN_API_KEY` from `.env`):

```bash
export ADMIN_API_KEY=$(grep '^ADMIN_API_KEY=' .env | cut -d= -f2-)

API_KEY=$(curl -s -X POST http://localhost:8000/v1/auth/api-keys \
  -H "Content-Type: application/json" -H "X-Admin-Key: $ADMIN_API_KEY" \
  -d '{"name": "quickstart"}' | python -c "import sys, json; print(json.load(sys.stdin)['api_key'])")

ALICE=$(curl -s -X POST http://localhost:8000/v1/accounts \
  -H "Content-Type: application/json" -H "X-API-Key: $API_KEY" \
  -d '{"owner_name": "Alice", "currency": "USD", "initial_balance": "100.0000"}' | python -c "import sys, json; print(json.load(sys.stdin)['id'])")

BOB=$(curl -s -X POST http://localhost:8000/v1/accounts \
  -H "Content-Type: application/json" -H "X-API-Key: $API_KEY" \
  -d '{"owner_name": "Bob", "currency": "USD", "initial_balance": "50.0000"}' | python -c "import sys, json; print(json.load(sys.stdin)['id'])")

PAYLOAD="{\"idempotency_key\": \"qs_transfer_001\", \"description\": \"Quickstart transfer\", \"entries\": [{\"account_id\": \"$ALICE\", \"amount\": \"-25.0000\", \"entry_type\": \"DEBIT\"}, {\"account_id\": \"$BOB\", \"amount\": \"25.0000\", \"entry_type\": \"CREDIT\"}]}"

curl -s -X POST http://localhost:8000/v1/transactions \
  -H "Content-Type: application/json" -H "X-API-Key: $API_KEY" -d "$PAYLOAD"

curl -s -X POST http://localhost:8000/v1/transactions \
  -H "Content-Type: application/json" -H "X-API-Key: $API_KEY" -d "$PAYLOAD"
```

The second `POST /v1/transactions` returns the exact original transaction (`id`, `$75.0000` / `$75.0000` balances) without debiting Alice a second time.

---

## Measured Load Tests & Zero-Drift Audit

Measured with `locustfile.py` against the Docker Compose stack (PostgreSQL 16 with `DB_POOL_SIZE=10` / `DB_MAX_OVERFLOW=5`, Redis 7, Uvicorn `--workers 4`, Celery `--concurrency=4`) on Docker Desktop WSL2 (8 vCPUs, 2.81 GiB RAM):

| Test profile | Commit | Duration | Users | Requests | Failures | RPS | p50 | p95 | p99 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Mixed** (before: PBKDF2 + 20/10 pool) | `fb44f31` | 60s | 25 | 2,812 | 1 (0.04%) | 47.77 | 240ms | 1,300ms | 2,200ms |
| **Mixed** (after: HMAC + 10/5 pool) | `12ec74d` | 60s | 25 | 5,113 | **0 (0.00%)** | **87.67** | **160ms** | **630ms** | **1,100ms** |
| **Hotspot** (before: PBKDF2 + 20/10 pool) | `fb44f31` | 60s | 25 | 2,192 | 26 (1.19%)* | 37.09 | 120ms | 2,900ms | 5,100ms |
| **Hotspot** (after: HMAC + 10/5 pool) | `12ec74d` | 60s | 25 | 1,690 | 37 (2.19%)* | 28.85 | 140ms | 4,000ms | 5,100ms |

*\*All failures in both hotspot runs were clean `503` backpressure responses from the 5-second distributed lock timeout — zero `500` errors and zero deadlocks. Moving API-key lookup from synchronous PBKDF2 to keyed `HMAC-SHA256` increased mixed-pool throughput by 83.5% and halved p95/p99 latency; single hot account pairs remain bounded by lock serialization.*

**Post-load PostgreSQL zero-drift audit** across `306` accounts, `10,018` transactions, `20,036` ledger entries, and `131` webhook deliveries (`DLQ` against `.invalid`) with `31` active PostgreSQL connections:
1. **`0`** account balance mismatches vs. entry sums
2. **`0`** unbalanced transactions (`SUM(amount) != 0`)
3. **`0`** negative balances (`balance < 0`)
4. **`0`** double reversals or reversal-of-reversal rows
5. **`0`** missing webhook outbox rows or orphan `PROCESSING` idempotency records

```bash
export ADMIN_API_KEY=$(grep '^ADMIN_API_KEY=' .env | cut -d= -f2-)
LOCUST_PROFILE=mixed PULSEENGINE_ADMIN_KEY="$ADMIN_API_KEY" \
  locust -f locustfile.py --headless --users 25 --spawn-rate 5 --run-time 60s --host http://127.0.0.1:8000
```

<details>
<summary>API Invariant Verification Screenshot (SQLite + FakeRedis concurrency &amp; idempotency capture)</summary>

![PulseEngine Live API Safety Checks](docs/screenshot.png)

*Real FastAPI responses across four invariant checks: balanced double-entry transfer, duplicate/tampered idempotency replay, admin key and double-refund protection, and 10 concurrent `$20` debits against a `$100` balance (zero overdraft).*

</details>

---

## Honest Postmortem

> An earlier version of PulseEngine had 70 "passing" tests only because `tests/conftest.py` silently ran against in-memory SQLite and `fakeredis`. Testing against real PostgreSQL 16 and Redis 7 exposed mid-crash double reversals, unauthenticated API-key creation, lost post-commit webhook events, and cross-session deadlocks.
>
> Read the full reproduction, AI-assistance disclosure, and before/after test output in [docs/what-my-ai-agent-called-complete.md](docs/what-my-ai-agent-called-complete.md).

---

## Security, Scope & Non-Goals

### Security Controls

- **Fail-closed provisioning (`X-Admin-Key`):** `POST /v1/auth/api-keys` and `POST /v1/auth/clients` require `ADMIN_API_KEY` (>= 32 non-whitespace characters) verified with `secrets.compare_digest` — returning `503` if unconfigured and `401` on invalid credentials.
- **Machine & Console Authentication:** High-entropy API keys (`X-API-Key`) use versioned keyed `HMAC-SHA256` (`hmac_sha256$<hex>` via `CREDENTIAL_HASH_SECRET`, with optional off-event-loop legacy PBKDF2 fallback via `ALLOW_LEGACY_API_KEY_HASHES`). OAuth client secrets use per-credential salted `PBKDF2-HMAC-SHA256` (10,000 iterations) to mint HMAC JWTs (`JWT_ALGORITHM`, default `HS256`; supports `HS256`/`HS384`/`HS512`). Optional Clerk `RS256` verification (`CLERK_ISSUER` + `CLERK_JWT_KEY` or `CLERK_JWKS_URL`) adds tenant-scoped access for `/app/*`.
- **Token-Bucket Rate Limiting:** Atomic Redis Lua token bucket enforces `1000` req/`60s` per principal on API routes and `20` req/`60s` per client IP on `/v1/auth/token` and `/v1/auth/refresh`, failing open with warning logs if Redis is unreachable.
- **SSRF Protection:** Webhook targets validate syntax, forbid private/loopback/metadata IPs, and perform async DNS resolution checks against DNS rebinding (`ALLOW_PRIVATE_WEBHOOK_URLS=false` by default).

### Explicit Non-Goals & Known Limits

- **Not a PCI-DSS card processor or external payment rail:** PulseEngine manages internal double-entry accounts and balances; it does not connect to card networks, ACH, or wire rails.
- **At-least-once webhook delivery:** If a Celery worker crashes mid-HTTP request and its 60s lease expires, another worker may retry delivery; webhook consumers should deduplicate on `X-PulseEngine-Delivery-ID`.
- **Single-region PostgreSQL + Redis topology:** Strong consistency via row locks trades multi-region active-active writes for strict zero-drift accounting; heavily contended single-account pairs return `503` backpressure once the 5s lock wait expires.
- **Optional Clerk console gate:** The `/app/*` web console requires `VITE_CLERK_PUBLISHABLE_KEY` and backend Clerk configuration; without Clerk configured, `/app/*` displays a configuration notice while the full backend API operates via `X-API-Key` or OAuth JWTs.

---

## API Endpoints

Interactive OpenAPI schemas are served at `http://localhost:8000/docs` when running locally.

<details>
<summary>Full API Reference (19 endpoints)</summary>

| Area | Method | Path | What it does |
|---|---|---|---|
| **Health** | `GET` | `/health/live` | Liveness check for the API process |
| | `GET` | `/health/ready` | Readiness check verifying PostgreSQL and Redis |
| **Auth** | `POST` | `/v1/auth/api-keys` | Create an `HMAC-SHA256` hashed API key (`X-Admin-Key`) |
| | `POST` | `/v1/auth/clients` | Register OAuth client credentials (`X-Admin-Key`) |
| | `POST` | `/v1/auth/token` | Exchange client credentials for `HS256` JWT tokens |
| | `POST` | `/v1/auth/refresh` | Rotate access and refresh tokens |
| **Accounts** | `POST` | `/v1/accounts` | Open a new ledger account |
| | `GET` | `/v1/accounts` | List accounts (UUIDv7 cursor pagination) |
| | `GET` | `/v1/accounts/{account_id}` | Fetch one account and its current balance |
| | `PATCH` | `/v1/accounts/{account_id}/close` | Soft-close an account (preserves audit trail) |
| | `GET` | `/v1/accounts/{account_id}/ledger` | View paginated ledger entries and running balances |
| **Transactions** | `POST` | `/v1/transactions` | Post a balanced transfer (`idempotency_key` in body) |
| | `GET` | `/v1/transactions` | List transactions (UUIDv7 cursor pagination) |
| | `GET` | `/v1/transactions/{transaction_id}` | Fetch a transaction and its ledger entries |
| | `POST` | `/v1/transactions/{transaction_id}/reverse` | Post a mirror reversal (optional `Idempotency-Key` header) |
| **Webhooks** | `POST` | `/v1/webhooks` | Subscribe an HTTPS URL to ledger events |
| | `GET` | `/v1/webhooks` | List webhook subscriptions (secrets masked) |
| | `DELETE` | `/v1/webhooks/{subscription_id}` | Deactivate a webhook subscription |
| | `GET` | `/v1/webhooks/{subscription_id}/deliveries` | Inspect delivery attempts and `DLQ` rows |

</details>

---

## Testing, Contributing & License

The backend suite runs against **real PostgreSQL 16 and Redis 7** and refuses to truncate any database whose name does not end in `_test`.

```bash
docker compose up -d postgres redis
export DATABASE_URL=postgresql+asyncpg://postgres:CHANGE_THIS_PASSWORD_IN_PRODUCTION@localhost:5432/pulseengine_test
export TEST_REDIS_URL=redis://localhost:6379/15
export ADMIN_API_KEY=your_test_admin_key_at_least_32_characters_long
pytest tests/ -v --cov=app --cov-fail-under=90 --cov-report=term-missing
ruff check app/ tests/ locustfile.py
```

Frontend unit & component tests:

```bash
cd frontend && npm test -- --run
```

- **Latest verified backend run (CI):** `88 passed`, `93.08%` coverage (`1,547 / 1,662` lines), `ruff check app/ tests/ locustfile.py` clean.
- **Latest verified frontend run:** `5 test files, 15 passed` (`vitest --run`).
- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md) for local environment setup, Alembic round-trip checks, and PR guidelines.
- **License:** MIT
