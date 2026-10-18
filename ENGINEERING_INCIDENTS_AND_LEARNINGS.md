# PulseEngine — Engineering Incidents & Learnings

> **What this is**: A record of the five hardest production bugs I hit while building PulseEngine, how I diagnosed them, and what I learned. Written for engineers who've stared at logs at 2 AM wondering what just happened.

---

## The Backstory

I built PulseEngine to learn distributed systems the hard way — by running into every classic concurrency bug, race condition, and framework edge case myself. No tutorials, no hand-holding. Just a spec, the documentation, and a lot of broken tests.

These aren't hypothetical scenarios. Each one broke the system in a way that would have caused real financial damage if it hit production.

---

## Incident 1: The Bidirectional Deadlock That Wasn't

### What Broke
Two users transferring money between the same accounts — Alice → Bob and Bob → Alice — simultaneously. The system froze. Workers held locks and waited on each other until timeouts fired. 503 errors everywhere.

### The Root Cause
Classic **circular wait** (Coffman Condition #4). Worker 1 locked Account A, then tried to lock Account B. Worker 2 did the reverse. Neither could proceed. My lock acquisition order was just "whatever order the request listed accounts."

### How I Fixed It
Sorted all account IDs **lexicographically (ascending UUID)** before acquiring any locks. Both workers now try to lock the same account first. The second worker waits. No circle possible — mathematically proven.

```python
# Before (broken)
for account_id in payload.account_ids:
    await lock.acquire(account_id)

# After (deadlock-free)
sorted_ids = sorted(set(str(a) for a in payload.account_ids))
for account_id in sorted_ids:
    await lock.acquire(account_id)
```

### What This Taught Me
Distributed deadlocks don't need complex detection algorithms. They need **global resource ordering**. If every participant acquires locks in the same deterministic order, circular wait is impossible by construction. This is Computer Science 101 that I had to relearn the hard way.

---

## Incident 2: Idempotency Keys That Crashed Instead of Returning 409

### What Broke
Two identical requests with a brand-new idempotency key hit the API at the exact same millisecond. One succeeded. The other threw a raw `IntegrityError` → 500 Internal Server Error. The client saw a server crash, not a "try again" response.

### The Root Cause
Classic **TOCTOU (Time-of-Check-Time-of-Use)** race. My code:
```python
record = await db.query(IdempotencyKey).filter(key=k).first()
if not record:
    db.add(IdempotencyKey(key=k, status="PROCESSING"))
    await db.commit()  # BOOM - unique constraint violation here
```
Both requests passed the `if not record` check. Both tried to insert. The second hit the DB unique constraint.

### How I Fixed It
**Lean on the database**. The unique constraint is the source of truth. Catch the constraint violation and map it to a clean 409:

```python
try:
    db.add(new_record)
    await db.flush()  # flush, don't commit yet
    return new_record
except IntegrityError:
    await db.rollback()
    raise IdempotencyConflictError("Request already in progress")
```

### What This Taught Me
Read-then-write checks **never** protect against concurrency. No matter how fast your SELECT is, two concurrent requests will both see "not found." The database unique constraint is the only arbiter that matters. Handle the constraint violation gracefully.

---

## Incident 3: SSRF Via Webhook URLs — The Cloud Metadata Exfiltration Vector

### What Broke
During a security review, I realized a malicious tenant could register a webhook pointing to `http://169.254.169.254/latest/meta-data/iam/security-credentials/` — the AWS instance metadata endpoint. When PulseEngine sent webhook notifications, it would happily POST signed payloads to internal cloud metadata services, potentially exfiltrating IAM credentials.

### The Root Cause
Webhook URL validation was basically "is this a string?" No scheme checking, no IP validation, no blocklist for metadata endpoints.

### How I Fixed It
**Two-layer defense**:

**Layer 1 — Schema validation (Pydantic):**
```python
def validate_target_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("Only http/https allowed")
    
    hostname = parsed.hostname.lower()
    
    # Block localhost and local domains
    if hostname in ("localhost", "local") or hostname.endswith((".localhost", ".local")):
        raise ValueError("Loopback addresses rejected")
    
    # Block cloud metadata endpoints
    if hostname in ("169.254.169.254", "metadata.google.internal", "instance-data"):
        raise ValueError("Cloud metadata endpoints forbidden")
    
    # Block RFC 1918 private ranges
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("Private IP ranges forbidden")
    except ValueError:
        pass  # Not an IP, that's fine
    
    return url
```

**Layer 2 — Runtime DNS rebinding guard (worker):**
```python
async def check_runtime_ssrf(target_url: str):
    # Resolve hostname at dispatch time
    addr_info = await loop.getaddrinfo(parsed.hostname, None)
    for _, _, _, _, sockaddr in addr_info:
        ip = ipaddress.ip_address(sockaddr[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local:
            raise ValueError("Resolved IP is private (SSRF violation)")
```

### What This Taught Me
**Never trust user-supplied URLs for outbound requests.** SSRF is one of the highest-impact vulnerabilities in modern cloud applications. Defense in depth is non-negotiable: validate at the API boundary, validate again at the worker before the HTTP call, and disable redirects.

---

## Incident 4: SQLAlchemy's MissingGreenlet — The Async ORM Trap

### What Broke
After committing a transaction with ledger entries, assigning `tx.entries = created_entries` crashed with:
```
sqlalchemy.exc.MissingGreenlet: greenlet_spawn has not been called; 
can't call await_only() here. Was IO attempted in an unexpected place?
```

### The Root Cause
SQLAlchemy 2.0 async relationships default to `lazy="select"`. When I assigned a collection to an ORM instance (`tx.entries = ...`), SQLAlchemy tried to inspect the existing relationship collection to handle cascades/backrefs. That inspection triggers a lazy load — which requires an active greenlet context. But I was outside any async context at that point.

### How I Fixed It
**Stop mutating ORM relationships after persistence**. Treat ORM models as write-only persistence units. Build response objects from explicit in-memory data:

```python
# Before (broken)
tx.entries = created_entries
await session.commit()
return TransactionResponse.model_validate(tx)

# After (works)
await session.commit()
# Don't touch tx.entries! Build response from what we already have:
return TransactionResponse(
    id=tx.id,
    entries=[EntryResponse.model_validate(e) for e in created_entries],
    ...
)
```

### What This Taught Me
**Async ORM models are not domain objects.** They're persistence proxies. Mutating relationships on managed instances after the async context ends triggers hidden I/O. Separate your persistence layer from your response layer explicitly. It's more verbose but it prevents an entire class of "works in tests, crashes in production" bugs.

---

## Incident 5: Reconciliation Math That Flagged Every New Account

### What Broke
Nightly reconciliation job screamed `DISCREPANCY_ALERT` on every newly created account with an initial balance. "Account balance doesn't match ledger entries!" But the accounts were perfectly fine.

### The Root Cause
Reconciliation formula:
```
calculated_balance = sum(ledger_entries.amount)
discrepancy = snapshot_balance - calculated_balance
```
When an account is created with `initial_balance: 5000.00`, no ledger entry exists for that opening balance. `sum(ledger_entries) == 0`. So `discrepancy == 5000.00` — flagged as critical.

### How I Fixed It
Added an explicit `initial_balance` column to the Account model and updated reconciliation:

```python
# In reconciliation_service.py
calculated = account.initial_balance + sum(entry.amount for entry in entries)
discrepancy = account.balance - calculated
```

Also added a database migration and backfilled existing accounts.

### What This Taught Me
**In financial systems, balance snapshots are a cache of history.** If money enters an account without a corresponding ledger entry, your audit trail is broken. Either journal every opening balance as a transaction, or store the baseline explicitly. "Implicit initial state" is a compliance nightmare.

---

## How I Debugged These (The Real Process)

| Incident | First Clue | What I Tried (Failed) | What Worked |
|----------|------------|----------------------|-------------|
| Deadlock | Workers stuck in `acquire()` | Random backoff retries | Global lock ordering (textbook solution) |
| Idempotency 500 | `IntegrityError` in logs | `SELECT FOR UPDATE` on check | Catch constraint violation → 409 |
| SSRF | Security audit finding | Blocklist `169.254.*` only | Dual-layer: schema + runtime DNS check |
| MissingGreenlet | Cryptic traceback | `await session.refresh()` | Don't mutate ORM after commit |
| Reconciliation | False alerts on new accounts | "Just ignore new accounts" | Add `initial_balance` column |

**Pattern**: The first thing I tried was usually a workaround. The real fix came from understanding *why* the system behaved that way — reading framework source, checking database docs, drawing state diagrams.

---

## For the Full 21-Incident Log

The complete engineering log with all 21 incidents (including lock timeout handling, reversal race conditions, cursor pagination collation bugs, OCC version conflicts, CORS misconfiguration, composite index optimization, stale idempotency replay, and CodeQL security hardening) is maintained locally in `LOCAL_ENGINEERING_INCIDENTS_FULL.md` for personal reference and interview prep.

---

*Built with broken tests, late nights, and a lot of reading source code.*