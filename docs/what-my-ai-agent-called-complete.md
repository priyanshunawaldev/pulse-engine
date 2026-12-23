# What my AI agent called complete, and what was broken

*Disclosure: I used AI agents both to build the initial version of PulseEngine and later to help audit, reproduce, and fix the bugs below. None of this is a "solo hero" story—AI helped me find the real failure modes once I stopped accepting "all tests pass" at face value and tested against real PostgreSQL, Redis, and Docker containers.*

---

## Why I audited a "passing" repo

On paper, PulseEngine looked done: CI existed, `README.md` talked about zero-sum double-entry accounting and deadlock-free distributed locking, and all 70 tests were green.

When I inspected a throwaway copy and ran it like a real system, five things fell apart immediately:

1. **All 70 tests ran on in-memory SQLite + `fakeredis`**—even though `.github/workflows/ci.yml` spun up PostgreSQL 16 and Redis 7. `tests/conftest.py` ignored `DATABASE_URL` and `REDIS_URL`.
2. **Mid-crash double reversal turned a balance of `100` into `110`.** `reverse_transaction()` committed the mirror refund first and updated `status = 'REVERSED'` in a *second* commit, with a random idempotency suffix (`rev_<id>_<hex>`).
3. **Anyone could create a working API key (and OAuth client) anonymously.** `POST /v1/auth/api-keys` and `POST /v1/auth/clients` had zero authentication dependencies.
4. **Webhook delivery records were inserted after the payment committed.** A crash in between silently dropped the event.
5. **Coverage was below the 90% CI gate** (and `README.md` said `88%` while `CONTRIBUTING.md` claimed `96.5%`).

---

## Red Phase: Reproducing every bug on real PostgreSQL 16 + Redis 7

Before touching a single line in `app/` or `alembic/`, I upgraded the environment to **Python 3.14.8** (aligned across `pyproject.toml`, `Dockerfile`, and `.github/workflows/ci.yml`), started real `postgres:16-alpine` and `redis:7-alpine` containers, rewrote `tests/conftest.py` to fail fast without Postgres and refuse to `TRUNCATE` any DB not ending in `_test`, and wrote `tests/test_bug_regressions.py` using infrastructure-boundary fault hooks only.

Verbatim output from the unmodified codebase on real PostgreSQL 16 (`pulseengine_test`) + Redis 7:

```text
platform win32 -- Python 3.14.8, pytest-9.2.0, pluggy-1.7.0
collected 9 items

tests\test_bug_regressions.py FFFF..F.F                                  [100%]

1. test_reversal_mid_crash_retry_does_not_double_refund
E  AssertionError: Double refund detected! Balance A became 110.0000 (expected 100.0000)
E  assert Decimal('110.0000') == Decimal('100.0000')

2. test_reversal_rejects_spent_funds_and_reversal_of_reversal
E  AssertionError: Expected 409 when reversing a reversal, got 200
E  assert 200 == 409

3. test_unauthenticated_auth_endpoints_and_full_route_audit
E  AssertionError: Anonymous /v1/auth/api-keys returned 201
E  assert 201 == 401

4. test_webhook_outbox_survives_post_commit_crash_and_rolls_back_on_precommit_error
E  AssertionError: Webhook outbox event lost after post-commit crash! Expected 1 PENDING row, found 0
E  assert 0 == 1

5. test_postgres_db_constraint_blocks_double_reversal_without_redis
E  AssertionError: Expected exactly 1x 200, got [200, 200, 200, 200, 200]
E  assert 5 == 1

6. test_redis_outage_fails_open_to_postgres
E  redis.exceptions.ConnectionError: Redis unreachable
(crashed at app/api/deps.py:90 inside check_rate_limit)

======================== 6 failed, 3 passed in 20.19s =========================
```

All three remaining tests passed on Postgres even with Redis locking bypassed:
- `test_postgres_row_lock_prevents_overdraft_without_redis`
- `test_postgres_bidirectional_transfers_no_deadlocks_without_redis`
- `test_postgres_concurrent_idempotency_race`

That `test_postgres_db_constraint_blocks_double_reversal_without_redis` line stung the most: when Redis locks were bypassed, **all 5 concurrent keyless reversals returned `200 OK`**.

---

## Second-order flaws caught in the AI's own hardening plan before coding

Before we wrote production code, auditing the remediation plan itself caught five subtle traps:

1. **Holding a Postgres row lock while waiting on Redis:** If a transaction opened `SELECT ... FOR UPDATE` and then tried to acquire a Redis lock, a Redis stall would pin database connections and cause pool exhaustion. *Fix:* peek account IDs unlocked, release the read snapshot (`rollback()`), acquire Redis locks (failing open if Redis is down), and only then open one short Postgres transaction.
2. **Outbox lease gap:** Without a lease column and atomic conditional `UPDATE ... RETURNING`, two Celery workers could pick up the same `PENDING` webhook or leave a crashed worker's row stuck in `PROCESSING` forever. *Fix:* `locked_until TIMESTAMPTZ`, 60s atomic lease claim before outbound HTTP, and a 30s Beat relay using `FOR UPDATE SKIP LOCKED` that recovers stale `PENDING`, due `FAILED`, and expired `PROCESSING` rows.
3. **SQL `ORDER BY` deadlock trap:** Postgres row locks must always be taken in deterministic ascending account UUID order inside every mutating code path (`order_by(Account.id.asc()).with_for_update()`), and reversals always lock `original_tx` *before* accounts (while normal transfers never lock an existing `transactions` row).
4. **Keyless reversal `200`/`409` clash:** Synthesizing a shared default idempotency key (`rev:{tx_id}`) would make duplicate *keyless* reversals silently replay `200 OK` instead of returning `409 Conflict`. *Fix:* only explicit client `Idempotency-Key` headers replay `200` (and return `409` on mismatch); keyless reversals always get a per-attempt key so any duplicate keyless retry returns `409`.
5. **Silent SQLite fallback:** Leaving `conftest.py` able to fall back quietly when `DATABASE_URL` wasn't set meant CI or a developer could accidentally claim "Postgres tested" without Postgres running. *Fix:* fail fast unless `DATABASE_URL` is Postgres (or `USE_SQLITE_TESTS=1` is explicitly passed) and abort `TRUNCATE` unless both the URL and `SELECT current_database()` end in `_test`.

---

## Production fixes & extra bugs caught along the way

1. **Schema-only migration `0003_reversal_outbox_invariants`:**
   - Added nullable unique FK `transactions.reversed_transaction_id` (`ON DELETE RESTRICT`).
   - Added `webhook_deliveries.locked_until`, `uq_webhook_delivery_sub_tx_event`, and partial index `ix_webhook_deliveries_outbox_pending` on `status IN ('PENDING', 'FAILED', 'PROCESSING')`.
   - Verified `alembic upgrade head && alembic downgrade -1 && alembic upgrade head` on real Postgres 16.
2. **Fail-closed `X-Admin-Key` auth:**
   - Both `POST /v1/auth/api-keys` and `POST /v1/auth/clients` require `X-Admin-Key` checked with constant-time `secrets.compare_digest`.
   - Returns `503` if `ADMIN_API_KEY` is unset, blank, or shorter than 32 non-whitespace chars; returns `401` on missing/wrong header.
   - Automated `app.routes` audit verifies every non-health/non-docs/non-token-exchange route rejects anonymous callers with `401`.
3. **Single-transaction atomic ledger, reversal, idempotency, and outbox:**
   - `INSERT ... ON CONFLICT (idempotency_key) DO NOTHING` on Postgres inside the single DB transaction.
   - Reversals commit mirror tx, `UPDATE transactions SET status='REVERSED' WHERE status='COMPLETED'`, idempotency completion, and `WebhookDelivery(status='PENDING')` atomically in one commit.
   - `await session.commit()` placed *outside* the rollback handler so post-commit failures never call `rollback()` on an already-committed session.
   - Worker DB sessions isolated per task via `NullPool` async engines disposed in `finally:`.
   - Retryable HTTP (`408`, `429`, `5xx`) and network errors back off before `DLQ`; non-retryable `4xx` go straight to `DLQ`.
   - Redis rate limiter and distributed locks both fail open to Postgres row locks with structured warning logs on `RedisError`/`OSError`.
4. **Real bugs caught during Green Phase & Docker boot:**
   - **`MissingGreenlet` reading ORM attrs after `rollback()`:** SQLAlchemy expires loaded attributes on `rollback()`, so reading `peek_tx.status.value` or `cached.response_body` after releasing the read snapshot crashed. Fixed by extracting values before `rollback()`.
   - **Production-only Docker crash (`ModuleNotFoundError: No module named 'packaging'`):** `kombu 5.7.0`'s Redis transport imports `packaging.version.Version`. Dev tests passed only because `pytest` pulled `packaging` in transitively. Fixed by pinning `celery[redis]>=5.4.0` and `packaging>=24.0` in `requirements.txt` and `pyproject.toml`.
   - **Stale package export in `app/workers/__init__.py`:** Removed the obsolete `trigger_webhooks_for_transaction` export after replacing it with `enqueue_webhook_deliveries` and `relay_pending_webhooks`.
   - **Overly broad test mock:** `test_runtime_ssrf_blocking_in_worker` mocked `BaseEventLoop.getaddrinfo` globally, hijacking `asyncpg`'s own TCP lookup for `localhost:5432` and returning port `443`. Scoped the mock to `attacker-rebinding.org`.

---

## Green Phase: Verbatim results on real PostgreSQL 16 + Redis 7

The exact unmodified `tests/test_bug_regressions.py` went from `6 failed, 3 passed` to **`9 passed`**.

Full suite (`ruff check` exit 0, `pytest` on real Postgres 16 + Redis 7):

```text
Found 13 errors (13 fixed, 0 remaining).
All checks passed!
RUFF_EXIT=0

platform win32 -- Python 3.14.8, pytest-9.2.0, pluggy-1.7.0
collected 82 items

tests\test_audit_vibe_blocks.py ......                                   [  7%]
tests\test_auth.py .........                                             [ 18%]
tests\test_bug_regressions.py .........                                  [ 29%]
tests\test_concurrency.py ..                                             [ 31%]
tests\test_coverage_boost.py ..........................                  [ 63%]
tests\test_health.py ......                                              [ 70%]
tests\test_idempotency.py ....                                           [ 75%]
tests\test_ledger.py ..............                                      [ 92%]
tests\test_reconciliation.py ..                                          [ 95%]
tests\test_webhooks.py ....                                              [100%]

TOTAL                                     1453     84    94%
Required test coverage of 90% reached. Total coverage: 94.22%
======================== 82 passed in 74.44s (0:01:14) ========================
PYTEST_EXIT=0
```

---

## Dockerized Locust load tests & 5-invariant Postgres audit

Environment: **Docker Desktop WSL2** (`CPUs=8`, `Memory=3017449472` bytes / ~2.81 GiB, `Kernel=6.18.58.1-microsoft-standard-WSL2`), 5 Linux containers (`python:3.14-slim` with Uvicorn `--workers 4`, Celery 5.7 prefork `--concurrency=4`, Celery Beat, PostgreSQL 16, Redis 7).

### Profile A — 60s Mixed Workload (100-account pool, 25 users, active webhook subscription)
```text
[Locust Summary] Profile=mixed | Requests=3609 | Failures(5xx/timeout/other)=0 | Expected409=0 | Expected422=0 | Unexpected=0 | RPS=60.12 | p50=200.00ms | p95=1100.00ms | p99=2200.00ms
```

### Profile B — 60s Hotspot Contention (single hot account pair, 25 users)
```text
[Locust Summary] Profile=hotspot | Requests=2749 | Failures(5xx/timeout/other)=30 | Expected409=0 | Expected422=0 | Unexpected=30 | RPS=41.80 | p50=87.00ms | p95=2600.00ms | p99=5100.00ms
Error report:
30  POST /v1/transactions [Create hotspot]: Unexpected transfer status 503: {"detail":"Could not acquire distributed lock for account '01a2a3b3-0e3a-76dd-b8f3-a86a5db30afd' within timeout."}
```
Read endpoints during Profile B remained fast: `GET /health/ready` p50=10ms / p95=34ms, `GET /v1/accounts/{id}` p50=20ms / p95=53ms, `POST /v1/transactions [Idempotent Replay]` p50=32ms / p95=81ms. Zero `500`s and zero deadlocks occurred.

### Post-load 5-invariant PostgreSQL audit
```text
 check_name | accounts | transactions | ledger_entries | webhook_subs | webhook_deliveries
------------+----------+--------------+----------------+--------------+--------------------
 COUNTS     |      102 |         3487 |           6974 |            1 |                 43

INV1_BALANCE_MISMATCH         | 0
INV2_NON_ZERO_SUM_TX          | 0
INV3_NEGATIVE_BALANCES        | 0
INV4A_DOUBLE_REVERSALS        | 0
INV4B_REVERSAL_OF_REVERSAL    | 0
INV5_MISSING_OUTBOX_ROWS      | 0
ORPHAN_PROCESSING_IDEMPOTENCY | 0

webhook_deliveries status: DLQ = 43 (all retried 3x against .invalid receiver)
```

Celery Beat dispatched `relay_pending_webhooks` every 30 seconds cleanly with zero cross-loop `asyncpg` errors.

---

## Why `ENGINEERING_INCIDENTS_AND_LEARNINGS.md` was deleted

The previous `ENGINEERING_INCIDENTS_AND_LEARNINGS.md` read like LinkedIn storytelling rather than an auditable engineering log:
- The index listed 10 incidents while the body detailed 5 with mismatched numbering.
- Incident #09 claimed reversals were protected from double-spending while mid-crash double reversal was still live.
- Incident #10 framed SHA-256 on 256-bit random tokens as a CWE-916 brute-force risk.

Deleting it leaves only claims backed by reproducible tests, migrations, and verbatim outputs in this repository.

---

## Known Limitations / Deferred Scope

- **Single-host Docker ceiling:** The measured 41–60 RPS reflects a single 2.81 GiB Docker Desktop VM running all 5 containers plus synchronous PBKDF2-HMAC-SHA256 (10,000 iterations) on the FastAPI event loop for every authenticated request. Offloading key hashing to a threadpool (or switching API key hashing to keyed HMAC-SHA256 since API keys are high-entropy random tokens) would significantly lower latency and raise throughput.
- **At-least-once webhook delivery:** Outbox + lease claiming prevents duplicate sends in the common case, but if a receiver accepts a POST and the worker dies before committing `DELIVERED`, the expired lease will re-deliver the event. Receivers must deduplicate using `X-PulseEngine-Delivery-ID`.
- **Static admin key vs. RBAC:** `X-Admin-Key` protects credential provisioning with a single shared secret rather than per-operator RBAC/audit logs or key rotation.
- **No automated test against live external webhook receiver in CI:** CI verifies SSRF blocking, outbox atomicity, lease skipping, and DLQ routing using mocked outbound HTTP.
- **`docker-compose.yml` obsolete `version` field:** Docker Compose prints a warning that `version: "3.8"` is ignored.
