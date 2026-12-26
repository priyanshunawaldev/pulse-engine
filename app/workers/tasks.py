import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.core.logging import logger
from app.models.base import uuid7_gen
from app.models.webhook import WebhookDelivery, WebhookSubscription
from app.schemas.webhook import (
    TEST_DOMAINS,
    is_cloud_metadata_ip,
    is_ip_private_or_restricted,
    validate_target_url,
)
from app.services.reconciliation_service import run_reconciliation
from app.workers.celery_app import celery_app

WEBHOOK_LEASE_SECONDS = 60
WEBHOOK_HTTP_TIMEOUT = httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0)


def generate_hmac_signature(secret: str, payload_bytes: bytes) -> str:
    """Generate SHA256 HMAC signature for webhook payload."""
    return hmac.new(secret.encode("utf-8"), payload_bytes, hashlib.sha256).hexdigest()


async def _run_with_isolated_session(coro_fn):
    """Create a per-task NullPool async engine & session and dispose cleanly on exit."""
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )
    try:
        async with session_factory() as session:
            return await coro_fn(session)
    finally:
        await engine.dispose()


async def check_runtime_ssrf(target_url: str) -> None:
    """
    Defense-in-depth Runtime SSRF Guard:
    1. Validates syntactic correctness, scheme, and non-private IP/domain rules.
    2. Resolves DNS asynchronously for external hostnames to detect DNS rebinding
       or dynamic domain attacks pointing to loopback, link-local, or private subnets.
    Honors settings.ALLOW_PRIVATE_WEBHOOK_URLS (default False).
    """
    validate_target_url(target_url)

    parsed = urlsplit(target_url.strip())
    hostname = (parsed.hostname or "").lower()

    if hostname == "testserver" or any(hostname.endswith(tld) for tld in TEST_DOMAINS):
        return

    ip_guard = is_cloud_metadata_ip if settings.ALLOW_PRIVATE_WEBHOOK_URLS else is_ip_private_or_restricted

    # If hostname is already a valid IP address, validate_target_url already checked it
    try:
        ip = ipaddress.ip_address(hostname)
        if ip_guard(ip):
            raise ValueError(f"Webhook target URL IP '{hostname}' is forbidden (private/cloud metadata address).")
        return
    except ValueError:
        pass

    # Resolve domain asynchronously to prevent DNS rebinding attacks
    loop = asyncio.get_running_loop()
    try:
        addr_info = await loop.getaddrinfo(hostname, None)
        for _, _, _, _, sockaddr in addr_info:
            ip_str = sockaddr[0]
            resolved_ip = ipaddress.ip_address(ip_str)
            if ip_guard(resolved_ip):
                raise ValueError(
                    f"Resolved IP '{ip_str}' for host '{hostname}' is forbidden (SSRF restricted subnet)."
                )
    except socket.gaierror:
        # Non-resolvable host; httpx will fail connection naturally
        pass


def _is_retryable_status(status_code: int) -> bool:
    """Retry only on 408 Request Timeout, 429 Too Many Requests, or 5xx server errors."""
    return status_code in (408, 429) or 500 <= status_code < 600


async def _claim_webhook_delivery(session: AsyncSession, delivery_id: uuid.UUID) -> int | None:
    """
    Atomically claim a webhook delivery row with a 60s lease before making outbound HTTP I/O.
    Returns the claimed attempt_count if this worker won the claim, or None if already
    delivered/DLQ/actively leased.
    """
    now = datetime.now(UTC)
    lease_until = now + timedelta(seconds=WEBHOOK_LEASE_SECONDS)

    claim_stmt = (
        update(WebhookDelivery)
        .where(
            WebhookDelivery.id == delivery_id,
            or_(
                WebhookDelivery.status == "PENDING",
                and_(
                    WebhookDelivery.status == "FAILED",
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= now,
                    ),
                ),
                and_(
                    WebhookDelivery.status == "PROCESSING",
                    WebhookDelivery.locked_until.is_not(None),
                    WebhookDelivery.locked_until <= now,
                ),
            ),
        )
        .values(
            status="PROCESSING",
            locked_until=lease_until,
            attempt_count=WebhookDelivery.attempt_count + 1,
            last_attempt_at=now,
        )
        .returning(WebhookDelivery.attempt_count)
    )
    claimed_attempt = (await session.execute(claim_stmt)).scalar_one_or_none()
    await session.commit()
    return claimed_attempt


async def _finalize_webhook_delivery(
    session: AsyncSession,
    delivery_id: uuid.UUID,
    claimed_attempt: int,
    **values,
) -> bool:
    """Finalize a claimed delivery only if this worker still owns the active attempt."""
    stmt = (
        update(WebhookDelivery)
        .where(
            WebhookDelivery.id == delivery_id,
            WebhookDelivery.status == "PROCESSING",
            WebhookDelivery.attempt_count == claimed_attempt,
        )
        .values(**values)
        .returning(WebhookDelivery.id)
    )
    updated = (await session.execute(stmt)).scalar_one_or_none()
    await session.commit()
    return updated is not None


async def _do_dispatch_webhook(session: AsyncSession, delivery_id_str: str) -> bool:
    """Internal implementation of leased webhook dispatching."""
    delivery_id = uuid.UUID(delivery_id_str)

    claimed_attempt = await _claim_webhook_delivery(session, delivery_id)
    if claimed_attempt is None:
        logger.info("webhook_claim_skipped", delivery_id=delivery_id_str)
        return False

    stmt = (
        select(WebhookDelivery)
        .options(selectinload(WebhookDelivery.subscription))
        .where(WebhookDelivery.id == delivery_id)
        .execution_options(populate_existing=True)
    )
    delivery = (await session.execute(stmt)).scalar_one_or_none()
    if not delivery:
        logger.error("webhook_delivery_not_found", delivery_id=delivery_id_str)
        return False

    subscription = delivery.subscription
    if not subscription or not subscription.is_active:
        await _finalize_webhook_delivery(
            session,
            delivery_id,
            claimed_attempt,
            status="DLQ",
            error_detail="Subscription deactivated before delivery",
            next_retry_at=None,
            locked_until=None,
        )
        logger.info(
            "webhook_delivery_skipped_inactive_subscription",
            delivery_id=delivery_id_str,
        )
        return False

    # Runtime SSRF Guard Check with DNS Rebinding Protection
    try:
        await check_runtime_ssrf(subscription.target_url)
    except ValueError as exc:
        await _finalize_webhook_delivery(
            session,
            delivery_id,
            claimed_attempt,
            status="DLQ",
            error_detail=f"SSRF security violation: {exc}",
            next_retry_at=None,
            locked_until=None,
        )
        logger.error(
            "webhook_ssrf_blocked",
            delivery_id=delivery_id_str,
            target_url=subscription.target_url,
            error=str(exc),
        )
        return False

    payload_bytes = json.dumps(delivery.payload, sort_keys=True, default=str).encode("utf-8")
    signature = generate_hmac_signature(subscription.secret, payload_bytes)

    headers = {
        "Content-Type": "application/json",
        "X-PulseEngine-Signature": f"sha256={signature}",
        "X-PulseEngine-Event": delivery.event_type,
        "X-PulseEngine-Delivery-ID": delivery_id_str,
    }

    last_status_code: int | None = None
    try:
        async with httpx.AsyncClient(timeout=WEBHOOK_HTTP_TIMEOUT, follow_redirects=False) as client:
            response = await client.post(
                subscription.target_url,
                content=payload_bytes,
                headers=headers,
            )
            status_code = response.status_code
            last_status_code = status_code

        if 200 <= status_code < 300:
            if not await _finalize_webhook_delivery(
                session,
                delivery_id,
                claimed_attempt,
                status="DELIVERED",
                response_status_code=status_code,
                error_detail=None,
                next_retry_at=None,
                locked_until=None,
            ):
                logger.warning("webhook_finalize_stale_lease", delivery_id=delivery_id_str, attempt=claimed_attempt)
                return False
            logger.info(
                "webhook_delivered_successfully",
                delivery_id=delivery_id_str,
                target_url=subscription.target_url,
            )
            return True

        # Non-retryable 4xx (except 408 and 429) goes straight to DLQ
        if not _is_retryable_status(status_code):
            await _finalize_webhook_delivery(
                session,
                delivery_id,
                claimed_attempt,
                status="DLQ",
                response_status_code=status_code,
                error_detail=f"Non-retryable HTTP {status_code}",
                next_retry_at=None,
                locked_until=None,
            )
            logger.error(
                "webhook_delivery_dlq_non_retryable",
                delivery_id=delivery_id_str,
                status_code=status_code,
            )
            return False

        raise httpx.HTTPStatusError(
            f"Retryable HTTP {status_code}",
            request=response.request,
            response=response,
        )

    except Exception as exc:
        err_msg = str(exc)[:1024]
        if claimed_attempt >= settings.WEBHOOK_MAX_RETRIES:
            await _finalize_webhook_delivery(
                session,
                delivery_id,
                claimed_attempt,
                status="DLQ",
                response_status_code=last_status_code,
                error_detail=err_msg,
                next_retry_at=None,
                locked_until=None,
            )
            logger.error(
                "webhook_delivery_moved_to_dlq",
                delivery_id=delivery_id_str,
                attempts=claimed_attempt,
                error=str(exc),
            )
            return False

        backoff_idx = min(claimed_attempt - 1, len(settings.WEBHOOK_RETRY_BACKOFF) - 1)
        retry_delay = settings.WEBHOOK_RETRY_BACKOFF[backoff_idx]
        await _finalize_webhook_delivery(
            session,
            delivery_id,
            claimed_attempt,
            status="FAILED",
            response_status_code=last_status_code,
            error_detail=err_msg,
            next_retry_at=datetime.now(UTC) + timedelta(seconds=retry_delay),
            locked_until=None,
        )
        raise exc


async def _dispatch_webhook_async(delivery_id_str: str, session: AsyncSession | None = None) -> bool:
    """Core async worker logic for sending HMAC-signed webhook with lease protection."""
    if session is not None:
        return await _do_dispatch_webhook(session, delivery_id_str)
    return await _run_with_isolated_session(lambda sess: _do_dispatch_webhook(sess, delivery_id_str))


@celery_app.task(
    bind=True,
    max_retries=3,
    acks_late=True,
)
def dispatch_webhook(self, delivery_id: str) -> None:
    """Celery task executing webhook delivery with exponential backoff and DLQ routing."""
    try:
        asyncio.run(_dispatch_webhook_async(delivery_id))
    except Exception as exc:
        retries = self.request.retries
        backoff_idx = min(retries, len(settings.WEBHOOK_RETRY_BACKOFF) - 1)
        countdown = settings.WEBHOOK_RETRY_BACKOFF[backoff_idx]
        logger.warning(
            "webhook_retrying",
            delivery_id=delivery_id,
            attempt=retries + 1,
            retry_in_seconds=countdown,
        )
        raise self.retry(exc=exc, countdown=countdown)


async def enqueue_webhook_deliveries(
    session: AsyncSession,
    transaction_id: uuid.UUID,
    account_ids: Sequence[uuid.UUID],
    event_type: str,
) -> list[str]:
    """
    Transactional Outbox writer: inserts PENDING WebhookDelivery rows inside the
    caller's active DB transaction. NEVER calls session.commit().
    """
    unique_account_ids = list({uuid.UUID(str(aid)) for aid in account_ids})
    if not unique_account_ids:
        return []

    stmt = select(WebhookSubscription).where(
        WebhookSubscription.account_id.in_(unique_account_ids),
        WebhookSubscription.is_active.is_(True),
    )
    subscriptions = list((await session.execute(stmt)).scalars().all())
    dialect_name = session.get_bind().dialect.name if session.get_bind() is not None else ""
    spawned_delivery_ids: list[str] = []

    for sub in subscriptions:
        if event_type not in sub.event_types and "*" not in sub.event_types:
            continue

        payload = {
            "event": event_type,
            "transaction_id": str(transaction_id),
            "account_id": str(sub.account_id),
            "timestamp": datetime.now(UTC).isoformat(),
        }

        if dialect_name == "postgresql":
            ins = (
                pg_insert(WebhookDelivery)
                .values(
                    id=uuid7_gen(),
                    subscription_id=sub.id,
                    transaction_id=transaction_id,
                    event_type=event_type,
                    payload=payload,
                    status="PENDING",
                )
                .on_conflict_do_nothing(
                    constraint="uq_webhook_delivery_sub_tx_event"
                )
                .returning(WebhookDelivery.id)
            )
            created_id = (await session.execute(ins)).scalar_one_or_none()
            if created_id is not None:
                spawned_delivery_ids.append(str(created_id))
        else:
            delivery = WebhookDelivery(
                subscription_id=sub.id,
                transaction_id=transaction_id,
                event_type=event_type,
                payload=payload,
                status="PENDING",
            )
            session.add(delivery)
            await session.flush()
            spawned_delivery_ids.append(str(delivery.id))

    return spawned_delivery_ids


async def _trigger_webhooks_for_transaction_async(
    transaction_id_str: str,
    account_ids_str: list[str],
    event_type: str,
    session: AsyncSession | None = None,
) -> list[str]:
    """Standalone wrapper that enqueues outbox records and commits."""
    account_uuids = [uuid.UUID(aid) for aid in account_ids_str]
    tx_uuid = uuid.UUID(transaction_id_str)

    async def _run(sess: AsyncSession) -> list[str]:
        ids = await enqueue_webhook_deliveries(sess, tx_uuid, account_uuids, event_type)
        await sess.commit()
        return ids

    if session is not None:
        return await _run(session)
    return await _run_with_isolated_session(_run)


async def relay_pending_webhooks_async(
    session: AsyncSession,
    batch_size: int = 100,
    min_age_seconds: int = 10,
) -> int:
    """
    Outbox relay sweeper: finds stale PENDING, due FAILED, and lease-expired PROCESSING
    deliveries using FOR UPDATE SKIP LOCKED on PostgreSQL and dispatches Celery tasks.
    """
    now = datetime.now(UTC)
    pending_cutoff = now - timedelta(seconds=min_age_seconds)
    dialect_name = session.get_bind().dialect.name if session.get_bind() is not None else ""

    stmt = (
        select(WebhookDelivery.id)
        .where(
            or_(
                and_(
                    WebhookDelivery.status == "PENDING",
                    WebhookDelivery.created_at <= pending_cutoff,
                ),
                and_(
                    WebhookDelivery.status == "FAILED",
                    or_(
                        WebhookDelivery.next_retry_at.is_(None),
                        WebhookDelivery.next_retry_at <= now,
                    ),
                ),
                and_(
                    WebhookDelivery.status == "PROCESSING",
                    WebhookDelivery.locked_until.is_not(None),
                    WebhookDelivery.locked_until <= now,
                ),
            )
        )
        .order_by(WebhookDelivery.created_at.asc())
        .limit(batch_size)
    )
    if dialect_name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    delivery_ids = list((await session.execute(stmt)).scalars().all())
    enqueued = 0
    for d_id in delivery_ids:
        try:
            dispatch_webhook.delay(str(d_id))
            enqueued += 1
        except Exception as exc:
            logger.warning("webhook_relay_enqueue_failed", delivery_id=str(d_id), error=str(exc))

    await session.commit()
    return enqueued


@celery_app.task
def relay_pending_webhooks() -> int:
    """Celery Beat task sweeping pending/retry/lease-expired outbox rows every 30s."""
    return asyncio.run(_run_with_isolated_session(relay_pending_webhooks_async))


@celery_app.task
def run_nightly_reconciliation() -> None:
    """Celery scheduled task running nightly financial audit."""
    asyncio.run(_run_with_isolated_session(run_reconciliation))
