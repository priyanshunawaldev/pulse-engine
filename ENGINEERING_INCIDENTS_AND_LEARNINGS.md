# PulseEngine — Technical Postmortem & Concurrency Log

> **Scope**: Production bug investigation, root cause analysis, and architectural hardening log for PulseEngine (Distributed Financial Ledger & Event Ingestion API).

---

## Executive Summary

Building a financial ledger requires strict invariants:
1. **Zero-sum double-entry invariant preservation** ($\sum \text{amounts} = 0$).
2. **Strict monotonic balance non-negativity** ($\text{balance} \ge 0$).
3. **Deadlock-free concurrent operations** under adversarial traffic bursts.
4. **Guaranteed idempotency** with SHA-256 payload tampering detection.

This document records production-grade challenges encountered during development, their underlying technical root causes, and permanent architectural resolutions.

---

## Technical Incident Index

| # | Category | Incident Title | Severity | Impact |
|---|---|---|---|---|
| **01** | Modern Standards | Subclass Type Divergence in RFC 9562 UUIDv7 (`uuid_utils` vs `uuid.UUID`) | High | Broken DB inserts & AsyncPG type crashes |
| **02** | Test Reliability | Missing C Lua Engine in In-Memory Redis Testing (`fakeredis` vs Redlock) | High | Test harness crashed on distributed locks |
| **03** | Async ORM | SQLAlchemy 2.0 Async Lazy-Loading Panic (`MissingGreenlet` on Relationship Reassignment) | Critical | 500 Internal Server Errors on transactions |
| **04** | Concurrency / Loops | Event Loop Clashing with Celery Asynchronous Dispatch (`asyncio.run` Collisions) | Critical | Server thread lockups during webhook dispatch |
| **05** | Distributed Locking | Cross-Account Circular Deadlocks in High-Frequency Bidirectional Transfers | Critical | Thread lockups, lock timeouts, 503 errors under load |
| **06** | Database-Backed Idempotency | Concurrent Idempotency Key Insertion Crashing with DB 500 Instead of 409 | High | Unhandled IntegrityError on duplicate in-flight requests |
| **07** | Application Security | Server-Side Request Forgery (SSRF) via Webhook Target URL Registration | Critical | Cloud metadata / VPC port scanning & credential exposure |
| **08** | Financial Invariants | False Reconciliation Discrepancy on Initial Account Balances | High | False compliance alerts on newly funded accounts |
| **09** | Concurrency / Reversal | Unlocked Transaction Reversal Permitting Concurrent Double-Reversal | Critical | Double-spending / duplicate refunds on reversals |
| **10** | Application Security / Hashing | Weak Cryptographic Hashing on API Keys (CWE-327/916) | Critical | Plain SHA-256 brute-force risk → migrated to PBKDF2-HMAC-SHA256 |

---

## Detailed Postmortems

### Incident 01: Subclass Type Divergence in RFC 9562 UUIDv7

#### 1. Symptom & Impact
When generating UUIDv7 IDs via `uuid_utils.uuid7()` and passing them to SQLAlchemy models or Pydantic schemas, queries failed and `asyncpg` threw unhandled type errors:
```
DataError: invalid input for query argument $1: UUID('...') (expected uuid.UUID, got uuid_utils.UUID)
```

#### 2. Root Cause Analysis
`uuid_utils` returns an instance of its own class `uuid_utils.UUID`. Although it mirrors the standard library API, `isinstance(uuid_utils.uuid7(), uuid.UUID)` evaluates to `False`. Modern async drivers (`asyncpg`, `pydantic-core`) use strict `PyUUID_Check` pointer assertions at the C/binary boundary.

#### 3. Resolution
Wrapped the generator in a centralized helper ensuring standard library compatibility:
```python
def uuid7_gen() -> uuid.UUID:
    return uuid.UUID(str(uuid_utils.uuid7()))
```

---

### Incident 02: Cross-Account Circular Deadlocks in High-Frequency Transfers

#### 1. Symptom & Impact
Simultaneous bidirectional transfers ($A \to B$ and $B \to A$) resulted in thread lockups, lock acquisition timeouts, and HTTP 503 responses under heavy concurrent load.

#### 2. Root Cause Analysis
Textbook **Circular Wait Condition** (Coffman Condition 4). Locks were acquired in the order accounts appeared in request payloads rather than a deterministic global order.

#### 3. Resolution
Enforced lexicographical ascending UUID sorting prior to lock acquisition:
```python
sorted_ids = sorted({str(a_id) for a_id in account_ids})
for acc_id_str in sorted_ids:
    lock = DistributedLock(redis=redis, key=f"account:{acc_id_str}")
    if not await lock.acquire():
        raise LockAcquisitionError(...)
```

---

### Incident 03: Concurrent Idempotency Key Insertion (IntegrityError 500)

#### 1. Symptom & Impact
Simultaneous duplicate submissions with the same new idempotency key resulted in raw database `IntegrityError` (HTTP 500) instead of a clean HTTP 409 Conflict.

#### 2. Root Cause Analysis
Read-then-write checks (`SELECT` followed by `INSERT`) fail under concurrency because both requests evaluate "not found" simultaneously before either commits.

#### 3. Resolution
Caught unique constraint violations on flush, rolled back the session, and mapped them to application conflict exceptions:
```python
try:
    session.add(new_record)
    await session.flush()
except IntegrityError:
    await session.rollback()
    raise IdempotencyConflictError("Request already in progress")
```

---

### Incident 04: Server-Side Request Forgery (SSRF) via Webhook Target URLs

#### 1. Symptom & Impact
Tenants could register webhook subscriptions pointing to internal RFC 1918 private subnets or cloud metadata services (`169.254.169.254`), exposing internal network ports and IAM credentials.

#### 2. Root Cause Analysis
Lack of protocol scheme enforcement, IP address validation, and private/loopback range blocking on `target_url` registration.

#### 3. Resolution
Implemented dual-layer SSRF protection:
1. **Schema Validation**: Restricts to `http`/`https`, blocks loopback (`127.0.0.0/8`), link-local (`169.254.0.0/16`), RFC 1918 private subnets, and cloud metadata hostnames.
2. **Worker Runtime Guard**: Asynchronous DNS resolution before network dispatch to detect DNS rebinding attacks.

---

### Incident 05: SQLAlchemy 2.0 Async Lazy-Loading Panic (`MissingGreenlet`)

#### 1. Symptom & Impact
Assigning ledger entry collections directly to transaction instances (`tx.entries = created_entries`) triggered `sqlalchemy.exc.MissingGreenlet` exceptions and HTTP 500 errors.

#### 2. Root Cause Analysis
SQLAlchemy 2.0 relationships default to `lazy="select"`. Assigning collection attributes triggers synchronous cascade inspection and lazy-load queries outside an active greenlet context.

#### 3. Resolution
Stopped mutating ORM relationship attributes after execution. Constructed API response schemas directly from in-memory domain objects.
