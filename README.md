# PulseEngine ⚡

> **High-Throughput Distributed Financial Ledger & Asynchronous Event Ingestion API**  
> Built with Python 3.12+, FastAPI, SQLAlchemy 2.0 (Async), PostgreSQL 16, Redis 7, Celery, and Docker.

[![CI Status](https://img.shields.io/badge/CI-Passing-brightgreen.svg)](#testing--verification)
[![Code Coverage](https://img.shields.io/badge/Coverage-94%25-green.svg)](#testing--verification)
[![Python Version](https://img.shields.io/badge/Python-3.14-blue.svg)](#tech-stack)
[![RFC Standard](https://img.shields.io/badge/RFC%209562-UUIDv7-purple.svg)](#distributed-systems-primitives)
[![License](https://img.shields.io/badge/License-MIT-lightgrey.svg)](#license)

---

## 📖 Overview

**PulseEngine** is an enterprise-grade financial ledger engineered to solve the hardest problems in distributed accounting: **concurrency race conditions**, **in-flight duplicate requests**, **cross-account deadlocks**, and **ledger reconciliation drift**.

Unlike traditional relational CRUD applications, PulseEngine enforces strict financial invariants at both the database and distributed layer:
- **Mathematical Zero-Sum Conservation**: Debits and credits across any multi-legged transaction must balance to zero ($\sum \Delta = 0$).
- **No Floating-Point Rounding**: All monetary math uses `NUMERIC(18, 4)` fixed-point arithmetic.
- **Deadlock-Free Locking**: Distributed locking across arbitrary numbers of accounts strictly in ascending UUID order eliminates circular waits.
- **Deterministic DB-Backed Idempotency**: Cryptographic SHA-256 payload verification blocks duplicate processing and enables instant replay.
- **Resilient Webhook Outbox**: Signed HMAC-SHA256 event deliveries with exponential backoff and Dead-Letter Queue (DLQ).
- **Audit-Only Nightly Reconciliation**: Periodic Celery Beat verification that flags snapshot balance discrepancies without silent mutations.

---

## 🏛️ System Architecture

```mermaid
flowchart TD
    Client["Client / Payment Gateway"]
    API["FastAPI Ingestion Node\n(PulseEngine)"]
    Redis[("Redis 7\n- Token Bucket Rate Limiter\n- Distributed Locks (Ascending UUID)\n- Celery Message Broker")]
    Postgres[("PostgreSQL 16\n- Accounts (Snapshot Balance)\n- Ledger Entries (Audit Log)\n- Idempotency Records\n- Webhook Deliveries")]
    CeleryWorker["Celery Worker\n- Webhook Dispatcher\n- HMAC-SHA256 Signer\n- Exponential Retry & DLQ"]
    CeleryBeat["Celery Beat\n- Nightly Reconciliation Task\n- Anomaly Audit Flagging"]
    WebhookReceiver["Customer Webhook Endpoint\n(X-PulseEngine-Signature)"]

    Client -->|"1. POST /v1/transactions\n(Idempotency-Key + Auth)"| API
    API -->|"2. Check Rate Limit (Lua)"| Redis
    API -->|"3. Idempotency Check & Payload Hash"| Postgres
    API -->|"4. Acquire Locks (ASC UUIDs)"| Redis
    API -->|"5. Atomic Double-Entry Commit"| Postgres
    API -->|"6. Release Locks (Lua)"| Redis
    API -->|"7. Enqueue Webhook Task"| Redis
    Redis --> CeleryWorker
    CeleryWorker -->|"8. Deliver POST with HMAC"| WebhookReceiver
    CeleryWorker -->|"9. Record DLQ Status on Failure"| Postgres
    CeleryBeat -->|"Nightly Ledger Reconciliation"| Postgres
```

### Transaction Processing Flow

```mermaid
sequenceDiagram
    autonumber
    actor Caller as Client
    participant API as FastAPI Ingestion
    participant R as Redis 7
    participant DB as PostgreSQL 16
    participant Q as Celery Worker

    Caller->>API: POST /v1/transactions (Header: Idempotency-Key)
    API->>R: Atomic Token Bucket (Lua script EVAL)
    alt Rate limit exceeded
        R-->>API: 429 Too Many Requests
        API-->>Caller: 429 Too Many Requests
    end
    API->>DB: Check idempotency_records WHERE key = :key
    alt Completed key exists
        DB-->>API: Return cached status & payload
        API-->>Caller: 200 OK (Cached response)
    else Key in-flight (status = IN_FLIGHT)
        API-->>Caller: 409 Conflict (Concurrent in-flight execution)
    end
    API->>DB: INSERT idempotency_record (status = IN_FLIGHT, hash = SHA256(payload))
    API->>R: Sort account UUIDs ascending & acquire locks
    API->>DB: BEGIN Transaction
    API->>DB: Verify accounts exist, are OPEN, and currencies match
    API->>DB: Verify sum(entries.amount) == 0.0000
    API->>DB: Verify source accounts have balance + amount >= 0
    API->>DB: INSERT transaction & ledger_entries
    API->>DB: UPDATE accounts SET balance = balance + delta, version = version + 1
    API->>DB: UPDATE idempotency_record SET status = COMPLETED, response = ...
    API->>DB: COMMIT
    API->>R: Release locks in reverse order (Atomic Lua script)
    API->>Q: dispatch_webhook.delay(event_type, payload)
    API-->>Caller: 201 Created (Transaction details & running balances)
```

---

## 🛡️ Core Financial & Distributed Primitives

### 1. Double-Entry Bookkeeping Invariant
Every transaction comprises $n \ge 2$ entries. Each entry represents either an asset debit or credit:
$$\sum_{i=1}^{n} \text{amount}_i = 0.0000$$
- Entries are immutable. To correct an error, the `/v1/transactions/{id}/reverse` endpoint posts a balanced mirror reversal transaction.
- Account snapshot balances are enforced by database check constraints: `balance >= 0.0000` (no overdraft).

### 2. Ascending UUID Distributed Locking (Deadlock Freedom)
When multiple concurrent transfers touch common accounts in reverse order (e.g. $A \to B$ and $B \to A$):
- PulseEngine extracts all target account IDs, deduplicates them, and sorts them lexicographically:
  $$\text{Sort}(\{A, B\}) \implies [\min(A, B), \max(A, B)]$$
- By acquiring locks strictly in ascending order, **circular wait (Coffman Condition 4)** is mathematically eliminated.
- Locks are released via an atomic Lua script verifying ownership token equality.

### 3. Database-Backed Idempotency Tracking
Every mutating request requires an `Idempotency-Key` HTTP header:
1. **Hash Verification**: A SHA-256 digest of the request payload is stored. If a caller reuses an existing idempotency key with a mutated payload, PulseEngine rejects it with `422 Unprocessable Content`.
2. **In-Flight Protection**: If two identical requests arrive concurrently, the second encounters an `IN_FLIGHT` record and is rejected with `409 Conflict`.
3. **Replay Caching**: Subsequent requests after completion return the exact original HTTP status and JSON response directly from cache.

### 4. Celery Webhooks & Dead-Letter Queue (DLQ)
- Each delivery computes an **HMAC-SHA256 signature** over the raw JSON payload using the subscriber's secret:
  $$\text{Header: } X\text{-PulseEngine-Signature: } \text{HMAC-SHA256}(secret, payload)$$
- Deliveries execute with exponential backoff: **5 seconds**, **30 seconds**, and **120 seconds**.
- After 3 failed attempts, the record is transitioned to `DLQ` status, enabling operator intervention and replay via `POST /v1/webhooks/deliveries/{id}/redeliver`.

### 5. Nightly Zero-Mutation Reconciliation
A scheduled Celery Beat task runs nightly across all accounts:
- Audits snapshot balances against journal entries:
  $$\text{Audit}(\text{Account}_i) \implies \text{Snapshot}_i \stackrel{?}{=} \sum_{j \in \text{Entries}_i} \text{Amount}_j$$
- Any discrepancy is recorded in `reconciliation_audits` with status `DISCREPANCY` and logged to alerting channels.
- **Strict Rule**: Zero automatic mutations. Ledgers never self-heal; human financial compliance review is required.

---

## 🚀 Quick Start (Docker Compose)

### Prerequisites
- Docker & Docker Compose installed.
- `.env` file configured with your secrets (see below).

### Environment Configuration

**IMPORTANT**: Before running, create your `.env` file:

```bash
# Copy the template
cp .env.example .env

# Edit .env and set your actual secrets
# NEVER commit .env to git (it's already in .gitignore)
```

**Required Environment Variables**:
```bash
# Security (CRITICAL - Generate strong random values)
SECRET_KEY=your_secret_key_here
ADMIN_API_KEY=your_admin_key_min_32_non_whitespace_chars
POSTGRES_PASSWORD=your_db_password_here
WEBHOOK_SECRET=your_webhook_secret_here
ALLOW_PRIVATE_WEBHOOK_URLS=false

# Database
POSTGRES_USER=postgres
POSTGRES_DB=pulseengine
DATABASE_URL=postgresql+asyncpg://postgres:your_db_password_here@postgres:5432/pulseengine

# Redis & Celery
REDIS_URL=redis://redis:6379/0
CELERY_BROKER_URL=redis://redis:6379/1
CELERY_RESULT_BACKEND=redis://redis:6379/2

# Application
APP_NAME=PulseEngine
APP_ENV=production
DEBUG=false
RATE_LIMIT_REQUESTS=1000
RATE_LIMIT_WINDOW_SECONDS=60
```

**Generate Secure Secrets**:
```bash
# Generate a SECRET_KEY
python -c "import secrets; print(secrets.token_urlsafe(64))"

# Generate WEBHOOK_SECRET
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### Spin up the Entire Platform
```bash
docker-compose up --build -d
```
This boots 5 containerized services with health checks:
1. `pulseengine_api` (FastAPI web server on port `8000`)
2. `pulseengine_postgres` (PostgreSQL 16 on port `5432`)
3. `pulseengine_redis` (Redis 7 on port `6379`)
4. `pulseengine_celery_worker` (Webhook background dispatcher)
5. `pulseengine_celery_beat` (Nightly reconciliation scheduler)

### Verify System Readiness
```bash
curl -i http://localhost:8000/health/ready
```
Response:
```json
{
  "status": "ready",
  "postgres": "ok",
  "redis": "ok"
}
```

---

## 🔑 Authentication & Rate Limiting

PulseEngine supports dual authentication:
1. **API Key (`X-API-Key`)**: Recommended for service-to-service machine clients. Stored in PostgreSQL as a salted SHA-256 hash.
2. **JWT Bearer Token**: Standard OAuth2 `client_credentials` grant with short-lived access tokens and refresh tokens.

### Generate an API Key (Requires `X-Admin-Key`)
Both `POST /v1/auth/api-keys` and `POST /v1/auth/clients` fail closed:
- Returns `503 Service Unavailable` if `ADMIN_API_KEY` is unset, blank, or shorter than 32 non-whitespace characters.
- Returns `401 Unauthorized` if `X-Admin-Key` is missing or mismatched (constant-time `secrets.compare_digest`).

```bash
curl -X POST http://localhost:8000/v1/auth/api-keys \
  -H "Content-Type: application/json" \
  -H "X-Admin-Key: $ADMIN_API_KEY" \
  -d '{"name": "Production Service"}'
```
Response:
```json
{
  "id": "019468ab-...",
  "name": "Production Service",
  "api_key": "pk_live_...",
  "created_at": "2026-10-17T12:00:00Z"
}
```

### Redis Token Bucket Rate Limiting
- Every authenticated principal (API key or JWT sub) is metered via an atomic Redis Lua script.
- Configured defaults: **100 tokens capacity**, **10 tokens/sec refill rate**.
- If tokens are exhausted, the server responds with `429 Too Many Requests` and headers indicating remaining balance and reset timing.

---

## 📡 API Reference

### Health & Monitoring
| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health/live` | Liveness probe (process responsive) |
| `GET` | `/health/ready` | Readiness probe (verifies PostgreSQL & Redis connections) |

### Authentication
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/auth/api-keys` | Generate new API key (hash stored, plaintext returned once) |
| `POST` | `/v1/auth/clients` | Register OAuth2 client credentials |
| `POST` | `/v1/auth/token` | Obtain JWT access + refresh tokens |
| `POST` | `/v1/auth/token/refresh` | Refresh an expired access token |

### Accounts
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/accounts` | Create account (UUIDv7, owner, currency, initial balance) |
| `GET` | `/v1/accounts` | List accounts (cursor-based pagination) |
| `GET` | `/v1/accounts/{id}` | Retrieve account details and current balance |
| `DELETE`| `/v1/accounts/{id}` | Soft-delete account closure (`status=CLOSED`) |

### Financial Transactions & Ledger
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/transactions` | Post multi-legged balanced transaction (requires `Idempotency-Key`) |
| `GET` | `/v1/transactions` | List transactions (cursor-based pagination) |
| `GET` | `/v1/transactions/{id}`| Retrieve transaction details and associated ledger entries |
| `POST` | `/v1/transactions/{id}/reverse` | Post a balanced mirror reversal transaction |
| `GET` | `/v1/accounts/{id}/entries` | Get full immutable ledger audit trail for an account |

### Webhooks
| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/webhooks/subscriptions` | Register webhook endpoint and subscribed event types |
| `GET` | `/v1/webhooks/subscriptions` | List active subscriptions |
| `DELETE`| `/v1/webhooks/subscriptions/{id}` | Deactivate webhook subscription |
| `GET` | `/v1/webhooks/deliveries` | Audit webhook delivery history & status |
| `POST` | `/v1/webhooks/deliveries/{id}/redeliver` | Manually redeliver a failed or DLQ webhook |

---

## ⚡ High-Throughput Load Testing (Locust)

PulseEngine includes an automated Locust stress test in `locustfile.py` designed to benchmark ledger ingestion, lock contention, and replay caching.

### Run Locust Headless (1,000 req/sec benchmark)
```bash
locust -f locustfile.py \
  --headless \
  --users 200 \
  --spawn-rate 50 \
  --run-time 60s \
  --host http://localhost:8000
```

### Run Locust with Interactive Web UI
```bash
locust -f locustfile.py --host http://localhost:8000
```
Then navigate to `http://localhost:8089` to monitor real-time request per second curves, failure rates, and p95 latency percentiles.

---

## 📊 Measured Load Test Benchmarks (Dockerized Linux Stack)

Executed via `locustfile.py` against the live 5-container Docker Compose stack (`python:3.14-slim`, Uvicorn `--workers 4`, Celery prefork `--concurrency=4`, PostgreSQL 16, Redis 7) on **Docker Desktop WSL2 (8 vCPUs, 2.81 GiB RAM, kernel 6.18.58.1)**.

| Profile | Duration | Users | Requests | Failures (`5xx`/timeout) | RPS | p50 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **A — Mixed (100-account pool, transfers + reads + replays + reversals + webhook outbox)** | 60s | 25 | 3,609 | **0 (0.00%)** | **60.12** | 200ms | 1,100ms | 2,200ms |
| **B — Hotspot (single hot account pair contention)** | 60s | 25 | 2,749 | **30 (1.09%)*** | **41.80** | 87ms | 2,600ms | 5,100ms |

*\*All 30 failures in Profile B were clean HTTP `503` backpressure responses from the 5s Redis distributed lock acquisition timeout on the single contended account (`zero` 500s, `zero` deadlocks). Read endpoints stayed fast during Profile B (`GET /health/ready` p50=10ms, `GET /v1/accounts/{id}` p50=20ms, idempotent replay p50=32ms).*

**Post-load 5-invariant PostgreSQL audit** (`102 accounts`, `3,487 transactions`, `6,974 ledger_entries`, `43 webhook_deliveries`):
- `INV1_BALANCE_MISMATCH`: `0`
- `INV2_NON_ZERO_SUM_TX`: `0`
- `INV3_NEGATIVE_BALANCES`: `0`
- `INV4A_DOUBLE_REVERSALS`: `0`
- `INV4B_REVERSAL_OF_REVERSAL`: `0`
- `INV5_MISSING_OUTBOX_ROWS`: `0`
- `ORPHAN_PROCESSING_IDEMPOTENCY`: `0`

**To reproduce:**
```bash
docker compose up -d --build
LOCUST_PROFILE=mixed PULSEENGINE_ADMIN_KEY="$ADMIN_API_KEY" \
  locust -f locustfile.py --headless --users 25 --spawn-rate 5 --run-time 60s --host http://127.0.0.1:8000
```

*Note: Single-host throughput reflects PBKDF2-HMAC-SHA256 (10,000 iterations) running synchronously on the event loop on every authenticated request inside a 2.81 GiB Docker Desktop VM. Moving key verification off the event loop (threadpool or caching key hashes) is documented under deferred scope.*

---

## 💼 Architecture Highlights & Postmortem

PulseEngine demonstrates:
- **Fail-closed auth & SSRF defense**: `X-Admin-Key` (≥32 non-whitespace chars) gating key/client minting, PBKDF2-HMAC-SHA256 credential storage, constant-time comparison, SSRF defense-in-depth (`ALLOW_PRIVATE_WEBHOOK_URLS=false`), and CORS allowlist enforcement.
- **Single-transaction invariants**: Atomic double-entry transfers, atomic reversals (`reversed_transaction_id` unique FK + conditional `COMPLETED -> REVERSED` update), Postgres `INSERT ... ON CONFLICT DO NOTHING` idempotency, and Redis fail-open to Postgres `SELECT ... FOR UPDATE`.
- **At-least-once transactional webhook outbox**: `WebhookDelivery` rows committed in the same DB transaction as the payment, 60s atomic lease claiming, retry backoff only on network/`408`/`429`/`5xx`, non-retryable `4xx` routed straight to `DLQ`, and a 30s Celery Beat `FOR UPDATE SKIP LOCKED` relay.
- **Honest remediation write-up**: See [docs/what-my-ai-agent-called-complete.md](docs/what-my-ai-agent-called-complete.md) for the exact Red-to-Green bugs found and fixed (with AI assistance disclosed).

---

## 🧪 Testing & Verification

The test suite runs against **real PostgreSQL 16 (`pulseengine_test`) and Redis 7** by default (no silent SQLite/FakeRedis fallback; refuses to truncate any database whose name does not end in `_test`).

```bash
export DATABASE_URL=postgresql+asyncpg://postgres:<password>@localhost:5432/pulseengine_test
export REDIS_URL=redis://localhost:6379/15
export ADMIN_API_KEY=your_test_admin_key_at_least_32_characters_long
pytest tests/ -v --cov=app --cov-fail-under=90 --cov-report=term-missing
```

Latest verified run on Python 3.14.8 + PostgreSQL 16 + Redis 7: **`82 passed`**, **`94.22%` coverage**, **`ruff check` clean (0 errors)**.

---

## 📄 License
This project is licensed under the MIT License.
