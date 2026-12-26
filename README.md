# PulseEngine

A backend money ledger that moves funds between accounts safely — so balances never break, retries never double-charge, and crashes never lose alerts.

Built with Python 3.14, FastAPI, SQLAlchemy 2.0 (async), PostgreSQL 16, Redis 7, Celery, Docker, and an optional React console.

---

## Install & Run

You need [Docker](https://docs.docker.com/get-docker/) (with Docker Compose).

```bash
# 1. Get the code and copy the settings template
git clone https://github.com/priyanshunawaldev/pulse-engine.git
cd pulse-engine
cp .env.example .env

# 2. Generate strong random secrets (paste them into .env)
python -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(48))"
python -c "import secrets; print('ADMIN_API_KEY=' + secrets.token_urlsafe(32))"
python -c "import secrets; print('WEBHOOK_SECRET=' + secrets.token_urlsafe(32))"
# Also set POSTGRES_PASSWORD and put that same password inside DATABASE_URL

# 3. Start everything
docker compose up --build -d

# 4. Check that the API, database, and Redis are healthy
curl -i http://localhost:8000/health/ready
```

When it is running:
- **API:** `http://localhost:8000` (interactive docs at `http://localhost:8000/docs`)
- **Web console:** `http://localhost:3000`
- **Services started (6):** `api` (FastAPI), `frontend` (React), `postgres` (PostgreSQL 16), `redis` (Redis 7), `celery-worker` (sends webhooks), and `celery-beat` (scheduled checks).

> Never commit your `.env` file. It is already listed in `.gitignore`.

---

## How It Works

Moving money in software is tricky when many requests arrive at the same time or the network drops halfway through. Here are the five rules PulseEngine enforces — in plain English, plus the exact engineering behind each one.

```mermaid
flowchart LR
    Client["App / Client"] --> API["FastAPI API"]
    API --> Redis["Redis 7\n(rate limits, locks, queue)"]
    API --> PG["PostgreSQL 16\n(accounts, entries, outbox)"]
    Redis --> Worker["Celery Worker\n(signed webhooks)"]
    Beat["Celery Beat\n(relay + nightly audit)"] --> PG
    Worker --> Hook["Webhook Receiver"]
```

1. **Every move must add up to zero (Double-Entry Bookkeeping)**
   Like a careful accountant's notebook, taking \$25 from Alice must always mean adding \$25 to Bob. Amounts are stored as exact fixed-point decimals (`NUMERIC(18, 4)`) so there are no rounding errors. Database rules block negative balances, and posted entries are never edited — mistakes are fixed with a mirror reversal transaction.

2. **Sending the same request twice never charges twice (Idempotency)**
   Every transfer carries an `idempotency_key` in the request body. Postgres records it with `INSERT ... ON CONFLICT DO NOTHING`: repeating the same request returns the original result, while reusing the key with different data is rejected (`422`). In-flight duplicates get `409 Conflict`. Reversals also accept an optional `Idempotency-Key` header.

3. **Two transfers crossing paths never freeze (Ordered Locking)**
   If Alice pays Bob at the exact same moment Bob pays Alice, a naive system can deadlock. PulseEngine sorts the account IDs in ascending UUID order before locking them. It tries Redis locks first and safely falls back ("fails open") to PostgreSQL `SELECT ... FOR UPDATE` row locks inside a single short database transaction if Redis goes down.

4. **Alerts never vanish if a server crashes (Transactional Webhook Outbox)**
   Webhook jobs are saved in the *same* database commit as the payment, so a crash right after payment cannot drop an event. A Celery worker claims each row with a 60-second lease, sends it with an `X-PulseEngine-Signature: sha256=<hex>` HMAC header, retries temporary failures (`408`, `429`, `5xx`, or network errors) after `5s`, `30s`, and `120s`, and moves permanent `4xx` errors or exhausted retries to `DLQ`. Celery Beat scans every 30 seconds (`FOR UPDATE SKIP LOCKED`) to recover stalled jobs.

5. **Nightly safety check — never silent fixes (Audit-Only Reconciliation)**
   Every night at `02:00 UTC`, a scheduled job compares each account's current balance to the sum of all its past entries. If anything ever disagrees, it writes a `DISCREPANCY` audit row for humans to review. It never edits balances automatically.

---

## Security & Access

- **Admin-gated setup:** Creating API keys (`POST /v1/auth/api-keys`) or OAuth clients (`POST /v1/auth/clients`) requires `X-Admin-Key`. If `ADMIN_API_KEY` is missing or shorter than 32 non-whitespace characters, those endpoints return `503`. Missing or wrong keys return `401`.
- **Two login styles for machines, optional Clerk login for humans:** Use `X-API-Key` or JWT Bearer tokens (`POST /v1/auth/token`) for backend services. High-entropy API keys are stored using versioned keyed `HMAC-SHA256` (`hmac_sha256$<hex>`) with `CREDENTIAL_HASH_SECRET` (optional legacy PBKDF2 fallback runs off the event loop via `ALLOW_LEGACY_API_KEY_HASHES`). OAuth client secrets use salted `PBKDF2-HMAC-SHA256` (10,000 iterations). All checks use constant-time comparison, and optional Clerk RS256 config enables tenant-scoped access to the web console (`/app/*`).
- **Rate limiting:** Atomic Redis token bucket — default `1000` requests per `60s` for API traffic and `20` per `60s` on auth token endpoints (fails open with warning logs if Redis is unreachable).
- **SSRF protection:** Webhook URLs pointing to private/internal IP ranges are blocked by default (`ALLOW_PRIVATE_WEBHOOK_URLS=false`).

### Quick Example: Create an API Key

```bash
export ADMIN_API_KEY="<your-admin-key-from-.env>"

curl -X POST http://localhost:8000/v1/auth/api-keys \
  -H "Content-Type: application/json" \
  -H "X-Admin-Key: $ADMIN_API_KEY" \
  -d '{"name": "My App"}'
```

---

## API Endpoints

Full interactive schemas are at `http://localhost:8000/docs` when the server is running.

| Area | Method | Path | What it does |
|---|---|---|---|
| **Health** | `GET` | `/health/live` | Checks that the API process is alive |
| | `GET` | `/health/ready` | Checks PostgreSQL and Redis connections |
| **Auth** | `POST` | `/v1/auth/api-keys` | Create an API key (needs `X-Admin-Key`) |
| | `POST` | `/v1/auth/clients` | Register OAuth client credentials (needs `X-Admin-Key`) |
| | `POST` | `/v1/auth/token` | Exchange client credentials for JWT tokens |
| | `POST` | `/v1/auth/refresh` | Refresh an expired access token |
| **Accounts** | `POST` | `/v1/accounts` | Open a new account |
| | `GET` | `/v1/accounts` | List accounts (cursor pagination) |
| | `GET` | `/v1/accounts/{account_id}` | View one account and its balance |
| | `PATCH` | `/v1/accounts/{account_id}/close` | Close an account (soft close) |
| | `GET` | `/v1/accounts/{account_id}/ledger` | View an account's entry history |
| **Transactions** | `POST` | `/v1/transactions` | Post a balanced transfer (`idempotency_key` in body) |
| | `GET` | `/v1/transactions` | List transactions (cursor pagination) |
| | `GET` | `/v1/transactions/{transaction_id}` | View a transaction and its entries |
| | `POST` | `/v1/transactions/{transaction_id}/reverse` | Post a mirror reversal (optional `Idempotency-Key` header) |
| **Webhooks** | `POST` | `/v1/webhooks` | Subscribe an HTTPS endpoint to events |
| | `GET` | `/v1/webhooks` | List webhook subscriptions |
| | `DELETE` | `/v1/webhooks/{subscription_id}` | Deactivate a subscription |
| | `GET` | `/v1/webhooks/{subscription_id}/deliveries` | Inspect delivery history and `DLQ` rows |

---

## Measured Load Test Results

Tested with `locustfile.py` against the Docker Compose stack (PostgreSQL 16, Redis 7, Uvicorn `--workers 4`, Celery `--concurrency=4`) on Docker Desktop WSL2 (8 vCPUs, 2.81 GiB RAM).

| Test profile | Commit | Duration | Users | Requests | Failures | RPS | p50 | p95 | p99 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **Mixed** (before: PBKDF2 + 20/10 pool) | `fb44f31` | 60s | 25 | 2,812 | 1 (0.04%) | 47.77 | 240ms | 1,300ms | 2,200ms |
| **Mixed** (after: HMAC + 10/5 pool) | `12ec74d` | 60s | 25 | 5,113 | **0 (0.00%)** | **87.67** | **160ms** | **630ms** | **1,100ms** |
| **Hotspot** (before: PBKDF2 + 20/10 pool) | `fb44f31` | 60s | 25 | 2,192 | 26 (1.19%)* | 37.09 | 120ms | 2,900ms | 5,100ms |
| **Hotspot** (after: HMAC + 10/5 pool) | `12ec74d` | 60s | 25 | 1,690 | 37 (2.19%)* | 28.85 | 140ms | 4,000ms | 5,100ms |

*\*All failures in both hotspot runs were clean `503` backpressure responses from the 5-second distributed lock timeout — zero `500` errors and zero deadlocks. Moving high-entropy API keys from synchronous PBKDF2 to keyed HMAC-SHA256 nearly doubled mixed-pool throughput (+83.5% RPS) and cut p95/p99 latency in half; a single contested account pair remains bounded by lock serialization.*

After the load tests, a full PostgreSQL check across `306` accounts, `10,018` transactions, `20,036` ledger entries, and `131` webhook deliveries (all `DLQ` against `.invalid`) found **`0` balance mismatches, `0` unbalanced transactions, `0` negative balances, `0` double reversals, `0` reversal-of-reversal rows, `0` missing outbox rows, and `0` orphan `PROCESSING` idempotency records** (`31` active PostgreSQL connections).

To run the load test yourself:

```bash
export ADMIN_API_KEY="<your-admin-key-from-.env>"
LOCUST_PROFILE=mixed PULSEENGINE_ADMIN_KEY="$ADMIN_API_KEY" \
  locust -f locustfile.py --headless --users 25 --spawn-rate 5 --run-time 60s --host http://127.0.0.1:8000
```

---

## Lessons Learned & Honest Postmortem

An earlier version of this project had "passing" tests only because they ran against fake in-memory databases (`SQLite` + `fakeredis`). Once audited on real PostgreSQL 16 and Redis 7, real bugs showed up — including double reversals after a mid-crash and missing authentication on key-creation endpoints.

Read the full write-up (including AI-assistance disclosure and before/after test output) in [docs/what-my-ai-agent-called-complete.md](docs/what-my-ai-agent-called-complete.md).

---

## Test

The backend test suite runs against **real PostgreSQL 16 and Redis 7** (it refuses to wipe any database whose name does not end in `_test`).

```bash
# Start Postgres and Redis if they are not already running
docker compose up -d postgres redis

# Run backend tests (requires a *_test database)
export DATABASE_URL=postgresql+asyncpg://postgres:<password>@localhost:5432/pulseengine_test
export REDIS_URL=redis://localhost:6379/15
export ADMIN_API_KEY=your_test_admin_key_at_least_32_characters_long
pytest tests/ -v --cov=app --cov-fail-under=90 --cov-report=term-missing
```

Latest verified backend run (Python 3.14.8, PostgreSQL 16, Redis 7): **`88 passed`**, **`93.28%` coverage**, `ruff check app/ tests/ locustfile.py` clean.

To run the frontend tests:

```bash
cd frontend && npm test -- --run
```

Latest verified frontend run: **`5` test files, `15 passed`**.

---

## Screenshot

![PulseEngine Live API Safety Checks](docs/screenshot.png)

*Real responses captured from the FastAPI ledger engine across four scenarios: balanced double-entry transfer, duplicate/tampered idempotency replay, admin key & double-refund protection, and 10 simultaneous `$20` debits against a `$100` balance (zero overdraft).*

---

## License

MIT
