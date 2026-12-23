"""
Strict Red-to-Green Regression Suite for PulseEngine.

Faults are injected strictly at infrastructure boundaries (SQLAlchemy Session/Engine
event hooks, Celery `.delay` broker publish, Redis `.eval` connection error) so these
EXACT unmodified tests reproduce the bugs on pre-fix HEAD and pass after remediation.
"""

import asyncio
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.idempotency import IdempotencyRecord
from app.models.transaction import LedgerEntry, Transaction, TransactionStatus
from app.models.webhook import WebhookDelivery
from app.services.lock_service import DistributedLock


async def _create_account(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    owner: str,
    balance: str,
) -> dict:
    resp = await client.post(
        "/v1/accounts",
        json={"owner_name": owner, "currency": "USD", "initial_balance": balance},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _post_transfer(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    src_id: str,
    dst_id: str,
    amount: str,
    key: str,
) -> httpx.Response:
    return await client.post(
        "/v1/transactions",
        json={
            "idempotency_key": key,
            "description": f"Transfer {key}",
            "entries": [
                {"account_id": src_id, "amount": f"-{amount}", "entry_type": "DEBIT"},
                {"account_id": dst_id, "amount": amount, "entry_type": "CREDIT"},
            ],
        },
        headers=auth_headers,
    )


# ---------------------------------------------------------------------------
# 1. Mid-crash double reversal (100 -> 110)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reversal_mid_crash_retry_does_not_double_refund(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    test_session_factory,
):
    """
    Simulate a hard crash immediately after the first DB commit during reversal.
    - On buggy code (2 commits: mirror tx then status=REVERSED), retrying refunds TWICE (A: 100 -> 110).
    - On fixed code (1 atomic commit), retrying rejects with 409 and A stays exactly 100.0000.
    """
    acc_a = await _create_account(client, auth_headers, "Reversal A", "100.0000")
    acc_b = await _create_account(client, auth_headers, "Reversal B", "50.0000")

    tx_resp = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "10.0000", "tx_midcrash_init")
    assert tx_resp.status_code == 200
    tx_id = tx_resp.json()["id"]

    # Inject crash on the FIRST commit during the reversal call
    crash_fired = {"done": False}

    def _crash_after_first_commit(session: Session) -> None:
        if not crash_fired["done"]:
            crash_fired["done"] = True
            raise RuntimeError("Simulated mid-reversal crash")

    from sqlalchemy.exc import InvalidRequestError

    event.listen(Session, "after_commit", _crash_after_first_commit)
    try:
        try:
            await client.post(f"/v1/transactions/{tx_id}/reverse", headers=auth_headers)
        except (RuntimeError, InvalidRequestError):
            pass
    finally:
        event.remove(Session, "after_commit", _crash_after_first_commit)

    assert crash_fired["done"] is True

    # Retry reversal after crash recovery (keyless retry)
    retry_resp = await client.post(f"/v1/transactions/{tx_id}/reverse", headers=auth_headers)

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])

    assert bal_a == Decimal("100.0000"), f"Double refund detected! Balance A became {bal_a} (expected 100.0000)"
    assert bal_b == Decimal("50.0000"), f"Double refund detected! Balance B became {bal_b} (expected 50.0000)"
    assert retry_resp.status_code == 409, f"Expected 409 on retry of committed reversal, got {retry_resp.status_code}"

    async with test_session_factory() as sess:
        tx_rows = (await sess.execute(select(Transaction))).scalars().all()
        assert len(tx_rows) == 2, f"Expected exactly 2 transactions (original + 1 reversal), got {len(tx_rows)}"


# ---------------------------------------------------------------------------
# 2. Reversal of spent funds & reversal of a reversal
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reversal_rejects_spent_funds_and_reversal_of_reversal(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
):
    acc_a = await _create_account(client, auth_headers, "Sender A", "100.0000")
    acc_b = await _create_account(client, auth_headers, "Middle B", "0.0000")
    acc_c = await _create_account(client, auth_headers, "Final C", "0.0000")

    tx1 = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "50.0000", "tx_spend_1")
    assert tx1.status_code == 200
    tx1_id = tx1.json()["id"]

    # B spends the entire 50.0000
    tx2 = await _post_transfer(client, auth_headers, acc_b["id"], acc_c["id"], "50.0000", "tx_spend_2")
    assert tx2.status_code == 200

    # Reversing tx1 must fail with 422 because B has 0.0000
    spent_rev = await client.post(f"/v1/transactions/{tx1_id}/reverse", headers=auth_headers)
    assert spent_rev.status_code == 422, f"Expected 422 when recipient spent funds, got {spent_rev.status_code}"

    # Verify tx1 remains COMPLETED
    tx1_after = (await client.get(f"/v1/transactions/{tx1_id}", headers=auth_headers)).json()
    assert tx1_after["status"] == "COMPLETED"

    # Now test reversal of a reversal
    acc_d = await _create_account(client, auth_headers, "RevSrc D", "100.0000")
    acc_e = await _create_account(client, auth_headers, "RevDst E", "0.0000")
    tx3 = await _post_transfer(client, auth_headers, acc_d["id"], acc_e["id"], "20.0000", "tx_rev_of_rev_init")
    assert tx3.status_code == 200

    rev1 = await client.post(f"/v1/transactions/{tx3.json()['id']}/reverse", headers=auth_headers)
    assert rev1.status_code == 200
    rev1_id = rev1.json()["id"]

    rev_of_rev = await client.post(f"/v1/transactions/{rev1_id}/reverse", headers=auth_headers)
    assert rev_of_rev.status_code == 409, f"Expected 409 when reversing a reversal, got {rev_of_rev.status_code}"


# ---------------------------------------------------------------------------
# 3. Unauthenticated auth endpoints + full app.routes security audit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unauthenticated_auth_endpoints_and_full_route_audit(
    client: httpx.AsyncClient,
    monkeypatch,
):
    from app.main import app

    # Anonymous calls to key/client creation must be rejected with 401
    r_key_anon = await client.post("/v1/auth/api-keys", json={"name": "Attacker Key"})
    assert r_key_anon.status_code == 401, f"Anonymous /v1/auth/api-keys returned {r_key_anon.status_code}"

    r_client_anon = await client.post("/v1/auth/clients", json={"name": "Attacker Client"})
    assert r_client_anon.status_code == 401, f"Anonymous /v1/auth/clients returned {r_client_anon.status_code}"

    # Forged X-Admin-Key must return 401
    forged = {"X-Admin-Key": "forged_admin_key_value_0123456789abcdef"}
    assert (await client.post("/v1/auth/api-keys", json={"name": "Forged"}, headers=forged)).status_code == 401
    assert (await client.post("/v1/auth/clients", json={"name": "Forged"}, headers=forged)).status_code == 401

    # Unset / blank / short (<32 non-whitespace chars) ADMIN_API_KEY must fail closed with 503
    for bad_admin_key in (None, "", "   ", "too_short_key_12345"):
        monkeypatch.setattr(settings, "ADMIN_API_KEY", bad_admin_key, raising=False)
        r_key = await client.post(
            "/v1/auth/api-keys",
            json={"name": "FailClosed"},
            headers={"X-Admin-Key": bad_admin_key or "anything"},
        )
        r_cli = await client.post(
            "/v1/auth/clients",
            json={"name": "FailClosed"},
            headers={"X-Admin-Key": bad_admin_key or "anything"},
        )
        assert r_key.status_code == 503, f"Expected 503 for ADMIN_API_KEY={bad_admin_key!r}, got {r_key.status_code}"
        assert r_cli.status_code == 503, f"Expected 503 for ADMIN_API_KEY={bad_admin_key!r}, got {r_cli.status_code}"

    # Restore valid test admin key for route audit
    monkeypatch.setattr(
        settings,
        "ADMIN_API_KEY",
        "adm_test_pulseengine_secret_key_0123456789abcdef",
        raising=False,
    )

    public_paths = {
        "/health/live",
        "/health/ready",
        "/v1/health/live",
        "/v1/health/ready",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
        "/v1/auth/token",
        "/v1/auth/refresh",
    }

    dummy_uuid = str(uuid.uuid4())
    openapi_paths = app.openapi().get("paths", {})
    assert any(path.startswith("/v1/accounts") for path in openapi_paths)
    assert any(path.startswith("/v1/transactions") for path in openapi_paths)

    for path, path_item in openapi_paths.items():
        if path in public_paths:
            continue
        url = (
            path.replace("{account_id}", dummy_uuid)
            .replace("{transaction_id}", dummy_uuid)
            .replace("{subscription_id}", dummy_uuid)
            .replace("{delivery_id}", dummy_uuid)
        )
        for method_name in sorted(path_item.keys()):
            method = method_name.upper()
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                continue
            kwargs = {"json": {}} if method in {"POST", "PUT", "PATCH"} else {}
            resp = await client.request(method, url, **kwargs)
            assert resp.status_code == 401, (
                f"Route {method} {path} allowed anonymous access with status {resp.status_code}: {resp.text}"
            )


# ---------------------------------------------------------------------------
# 4. Transactional webhook outbox (post-commit survival, pre-commit rollback, relay)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_webhook_outbox_survives_post_commit_crash_and_rolls_back_on_precommit_error(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    test_engine,
    test_session_factory,
):
    acc_a = await _create_account(client, auth_headers, "Outbox A", "200.0000")
    acc_b = await _create_account(client, auth_headers, "Outbox B", "0.0000")

    sub_resp = await client.post(
        "/v1/webhooks",
        json={
            "account_id": acc_a["id"],
            "target_url": "https://webhook.site/outbox-test",
            "event_types": ["transaction.completed"],
        },
        headers=auth_headers,
    )
    assert sub_resp.status_code == 201

    # Part A: Crash immediately after the FIRST commit (and broker publish fails).
    # With transactional outbox, the PENDING delivery row is ALREADY committed in that same tx.
    crash_fired = {"done": False}

    def _crash_after_payment_commit(session: Session) -> None:
        if not crash_fired["done"]:
            crash_fired["done"] = True
            raise RuntimeError("Simulated crash right after payment commit")

    from sqlalchemy.exc import InvalidRequestError

    with patch("app.workers.tasks.dispatch_webhook.delay", side_effect=RuntimeError("broker down")):
        event.listen(Session, "after_commit", _crash_after_payment_commit)
        try:
            try:
                await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "25.0000", "tx_outbox_postcrash")
            except (RuntimeError, InvalidRequestError):
                pass
        finally:
            event.remove(Session, "after_commit", _crash_after_payment_commit)

    assert crash_fired["done"] is True

    async with test_session_factory() as sess:
        tx = (
            await sess.execute(select(Transaction).where(Transaction.idempotency_key == "tx_outbox_postcrash"))
        ).scalar_one_or_none()
        assert tx is not None, "Payment should have committed before post-commit crash"

        deliveries = (
            await sess.execute(select(WebhookDelivery).where(WebhookDelivery.transaction_id == tx.id))
        ).scalars().all()
        assert len(deliveries) == 1, (
            f"Webhook outbox event lost after post-commit crash! Expected 1 PENDING row, found {len(deliveries)}"
        )
        assert deliveries[0].status == "PENDING"
        committed_delivery_id = deliveries[0].id

    # Part B: Fault when inserting into webhook_deliveries BEFORE commit must roll back payment atomically.
    def _fail_outbox_insert(conn, cursor, statement, parameters, context, executemany):
        if "insert into webhook_deliveries" in statement.lower():
            raise RuntimeError("Simulated DB error inserting webhook_deliveries")

    event.listen(test_engine.sync_engine, "before_cursor_execute", _fail_outbox_insert)
    try:
        try:
            resp_fail = await _post_transfer(
                client, auth_headers, acc_a["id"], acc_b["id"], "30.0000", "tx_outbox_precommit_fail"
            )
            assert resp_fail.status_code >= 500, "Pre-commit outbox failure must not silently succeed"
        except RuntimeError:
            pass
    finally:
        event.remove(test_engine.sync_engine, "before_cursor_execute", _fail_outbox_insert)

    async with test_session_factory() as sess:
        tx_rolled_back = (
            await sess.execute(select(Transaction).where(Transaction.idempotency_key == "tx_outbox_precommit_fail"))
        ).scalar_one_or_none()
        assert tx_rolled_back is None, "Payment must roll back if outbox insert fails before commit"

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("175.0000"), f"Balance drifted after failed outbox insert: {bal_a}"

    # Part C: Relay pickup + duplicate-claim rejection in worker dispatch
    from app.workers.tasks import _dispatch_webhook_async, relay_pending_webhooks_async

    with patch("app.workers.tasks.dispatch_webhook.delay") as mock_delay:
        async with test_session_factory() as sess:
            picked = await relay_pending_webhooks_async(sess, min_age_seconds=0)
        assert picked >= 1
        mock_delay.assert_any_call(str(committed_delivery_id))

    # Simulate already-leased PROCESSING row; worker must reject duplicate claim
    from datetime import UTC, datetime, timedelta

    async with test_session_factory() as sess:
        row = await sess.get(WebhookDelivery, committed_delivery_id)
        row.status = "PROCESSING"
        row.locked_until = datetime.now(UTC) + timedelta(seconds=60)
        await sess.commit()

    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as mock_http:
        async with test_session_factory() as sess:
            claimed = await _dispatch_webhook_async(str(committed_delivery_id), session=sess)
        assert claimed is False
        mock_http.assert_not_called()


# ---------------------------------------------------------------------------
# 5. Real Postgres: row locks prevent overdraft WITHOUT Redis locks
# ---------------------------------------------------------------------------


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_row_lock_prevents_overdraft_without_redis(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
):
    acc_a = await _create_account(client, auth_headers, "PG Hot", "100.0000")
    acc_b = await _create_account(client, auth_headers, "PG Cold", "0.0000")

    with (
        patch.object(DistributedLock, "acquire", new_callable=AsyncMock, return_value=True),
        patch.object(DistributedLock, "release", new_callable=AsyncMock, return_value=True),
    ):
        tasks = [
            _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "10.0000", f"pg_overdraft_{i}")
            for i in range(20)
        ]
        responses = await asyncio.gather(*tasks)

    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 10, f"Expected 10x 200, got statuses={statuses}"
    assert statuses.count(422) == 10, f"Expected 10x 422, got statuses={statuses}"

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("0.0000")
    assert bal_b == Decimal("100.0000")


# ---------------------------------------------------------------------------
# 6. Real Postgres: bidirectional transfers deadlock-free WITHOUT Redis locks
# ---------------------------------------------------------------------------


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_bidirectional_transfers_no_deadlocks_without_redis(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
):
    acc_a = await _create_account(client, auth_headers, "PG Peer A", "500.0000")
    acc_b = await _create_account(client, auth_headers, "PG Peer B", "500.0000")

    with (
        patch.object(DistributedLock, "acquire", new_callable=AsyncMock, return_value=True),
        patch.object(DistributedLock, "release", new_callable=AsyncMock, return_value=True),
    ):
        tasks = []
        for i in range(10):
            tasks.append(_post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "15.0000", f"pg_bidir_ab_{i}"))
            tasks.append(_post_transfer(client, auth_headers, acc_b["id"], acc_a["id"], "15.0000", f"pg_bidir_ba_{i}"))
        responses = await asyncio.gather(*tasks)

    statuses = [r.status_code for r in responses]
    assert all(s == 200 for s in statuses), f"Deadlock/error in bidirectional transfers: {statuses}"

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("500.0000")
    assert bal_b == Decimal("500.0000")


# ---------------------------------------------------------------------------
# 7. Real Postgres: DB constraint blocks double reversal WITHOUT Redis locks
# ---------------------------------------------------------------------------


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_db_constraint_blocks_double_reversal_without_redis(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
):
    acc_a = await _create_account(client, auth_headers, "PG Rev A", "100.0000")
    acc_b = await _create_account(client, auth_headers, "PG Rev B", "100.0000")

    tx1 = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "10.0000", "pg_rev_init_1")
    assert tx1.status_code == 200
    tx1_id = tx1.json()["id"]

    with (
        patch.object(DistributedLock, "acquire", new_callable=AsyncMock, return_value=True),
        patch.object(DistributedLock, "release", new_callable=AsyncMock, return_value=True),
    ):
        responses = await asyncio.gather(
            *[client.post(f"/v1/transactions/{tx1_id}/reverse", headers=auth_headers) for _ in range(5)]
        )

    statuses = [r.status_code for r in responses]
    assert statuses.count(200) == 1, f"Expected exactly 1x 200, got {statuses}"
    assert statuses.count(409) == 4, f"Expected exactly 4x 409, got {statuses}"

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("100.0000")
    assert bal_b == Decimal("100.0000")

    # Explicit Idempotency-Key retry -> 200 replay; mismatched tx with same key -> 409
    tx2 = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "10.0000", "pg_rev_init_2")
    tx3 = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "10.0000", "pg_rev_init_3")
    assert tx2.status_code == 200 and tx3.status_code == 200

    rev_headers = {**auth_headers, "Idempotency-Key": "explicit_rev_key_001"}
    r_first = await client.post(f"/v1/transactions/{tx2.json()['id']}/reverse", headers=rev_headers)
    assert r_first.status_code == 200

    r_replay = await client.post(f"/v1/transactions/{tx2.json()['id']}/reverse", headers=rev_headers)
    assert r_replay.status_code == 200
    assert r_replay.json()["id"] == r_first.json()["id"]

    r_mismatch = await client.post(f"/v1/transactions/{tx3.json()['id']}/reverse", headers=rev_headers)
    assert r_mismatch.status_code == 409, f"Expected 409 on mismatched reversal key, got {r_mismatch.status_code}"


# ---------------------------------------------------------------------------
# 8. Real Postgres: concurrent idempotency race (zero 500s, zero orphan PROCESSING)
# ---------------------------------------------------------------------------


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_postgres_concurrent_idempotency_race(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    test_session_factory,
):
    acc_a = await _create_account(client, auth_headers, "PG Idem A", "500.0000")
    acc_b = await _create_account(client, auth_headers, "PG Idem B", "0.0000")

    key = "pg_concurrent_idem_race_001"
    responses = await asyncio.gather(
        *[_post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "30.0000", key) for _ in range(10)]
    )

    statuses = [r.status_code for r in responses]
    assert 500 not in statuses, f"Got 500 during idempotency race: {statuses}"
    assert all(s in (200, 409) for s in statuses), f"Unexpected status codes: {statuses}"
    assert 200 in statuses

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("470.0000")
    assert bal_b == Decimal("30.0000")

    async with test_session_factory() as sess:
        stuck = (
            await sess.execute(select(IdempotencyRecord).where(IdempotencyRecord.status == "PROCESSING"))
        ).scalars().all()
        assert len(stuck) == 0, f"Found orphaned PROCESSING idempotency rows: {stuck}"


# ---------------------------------------------------------------------------
# 9. Redis outage fails open to Postgres row locks with structured warning
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_redis_outage_fails_open_to_postgres(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    test_session_factory,
):
    acc_a = await _create_account(client, auth_headers, "RedisDown A", "100.0000")
    acc_b = await _create_account(client, auth_headers, "RedisDown B", "0.0000")

    import structlog.testing

    # Simulate total Redis outage during transfer execution
    with (
        structlog.testing.capture_logs() as cap_logs,
        patch("redis.asyncio.Redis.eval", side_effect=RedisConnectionError("Redis unreachable")),
    ):
        resp = await _post_transfer(client, auth_headers, acc_a["id"], acc_b["id"], "20.0000", "tx_redis_down_ok")

    assert resp.status_code == 200, f"Expected fail-open 200 during Redis outage, got {resp.status_code}: {resp.text}"
    assert any(log.get("log_level") == "warning" and "redis" in str(log).lower() for log in cap_logs), (
        f"Expected structured warning log about Redis fail-open, got: {cap_logs}"
    )

    bal_a = Decimal((await client.get(f"/v1/accounts/{acc_a['id']}", headers=auth_headers)).json()["balance"])
    bal_b = Decimal((await client.get(f"/v1/accounts/{acc_b['id']}", headers=auth_headers)).json()["balance"])
    assert bal_a == Decimal("80.0000")
    assert bal_b == Decimal("20.0000")

    async with test_session_factory() as sess:
        tx = (
            await sess.execute(select(Transaction).where(Transaction.idempotency_key == "tx_redis_down_ok"))
        ).scalar_one()
        assert tx.status == TransactionStatus.COMPLETED
        entries = (
            await sess.execute(select(LedgerEntry).where(LedgerEntry.transaction_id == tx.id))
        ).scalars().all()
        assert sum((e.amount for e in entries), Decimal("0.0000")) == Decimal("0.0000")
