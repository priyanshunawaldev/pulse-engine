import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import logger
from app.models.base import uuid7_gen
from app.models.idempotency import IdempotencyRecord


class IdempotencyError(Exception):
    """Base exception for idempotency violations."""
    pass


class IdempotencyConflictError(IdempotencyError):
    """Raised when an operation with the same idempotency key is currently in progress."""
    pass


class IdempotencyPayloadMismatchError(IdempotencyError):
    """Raised when the same idempotency key is submitted with a different request payload."""
    pass


def compute_request_hash(payload: Any) -> str:
    """Compute a deterministic SHA-256 hash of the request payload."""
    if isinstance(payload, str):
        serialized = payload
    else:
        serialized = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _is_expired(record: IdempotencyRecord, now: datetime) -> bool:
    rec_expires_at = (
        record.expires_at
        if record.expires_at.tzinfo is not None
        else record.expires_at.replace(tzinfo=UTC)
    )
    return rec_expires_at <= now


async def lookup_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    request_hash: str,
) -> IdempotencyRecord | None:
    """
    Read-only lookup for an active idempotency record:
    - COMPLETED + matching hash -> returns record (for replay)
    - Active + mismatched hash -> raises IdempotencyPayloadMismatchError
    - Active + PROCESSING -> raises IdempotencyConflictError
    - Missing / expired / FAILED -> returns None
    """
    now = datetime.now(UTC)
    stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record is None or _is_expired(record, now):
        return None

    if record.request_hash != request_hash:
        raise IdempotencyPayloadMismatchError(
            f"Idempotency key '{idempotency_key}' was previously used with a different request payload."
        )
    if record.status == "PROCESSING":
        raise IdempotencyConflictError(
            f"A request with idempotency key '{idempotency_key}' is currently being processed."
        )
    if record.status == "COMPLETED":
        return record
    return None


async def check_or_create_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    request_hash: str,
    ttl_hours: int = 24,
) -> tuple[IdempotencyRecord, bool]:
    """
    Atomically checks or claims an idempotency record inside the active DB transaction.
    On PostgreSQL, uses INSERT ... ON CONFLICT (idempotency_key) DO NOTHING so concurrent
    racers serialize cleanly without raising unhandled IntegrityError 500s or leaving
    orphaned PROCESSING rows when a loser rolls back.
    """
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=ttl_hours)
    dialect_name = session.get_bind().dialect.name if session.get_bind() is not None else ""

    if dialect_name == "postgresql":
        insert_stmt = (
            pg_insert(IdempotencyRecord)
            .values(
                id=uuid7_gen(),
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                status="PROCESSING",
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(IdempotencyRecord.id)
        )
        inserted_id = (await session.execute(insert_stmt)).scalar_one_or_none()
        if inserted_id is not None:
            record = await session.get(IdempotencyRecord, inserted_id)
            return record, False

        # Existing record won the unique slot — lock/inspect it cleanly
        stmt = (
            select(IdempotencyRecord)
            .where(IdempotencyRecord.idempotency_key == idempotency_key)
            .with_for_update()
        )
        record = (await session.execute(stmt)).scalar_one_or_none()
    else:
        stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
        record = (await session.execute(stmt)).scalar_one_or_none()

    if record is not None:
        if _is_expired(record, now):
            logger.info("idempotency_key_expired_resetting", idempotency_key=idempotency_key)
            record.status = "PROCESSING"
            record.request_hash = request_hash
            record.expires_at = expires_at
            record.response_status_code = None
            record.response_body = None
            await session.flush()
            return record, False

        if record.request_hash != request_hash:
            logger.warning(
                "idempotency_payload_mismatch",
                idempotency_key=idempotency_key,
                expected_hash=record.request_hash,
                received_hash=request_hash,
            )
            raise IdempotencyPayloadMismatchError(
                f"Idempotency key '{idempotency_key}' was previously used with a different request payload."
            )

        if record.status == "PROCESSING":
            logger.info("idempotency_concurrent_in_flight", idempotency_key=idempotency_key)
            raise IdempotencyConflictError(
                f"A request with idempotency key '{idempotency_key}' is currently being processed."
            )

        if record.status == "COMPLETED":
            logger.info("idempotency_cache_hit", idempotency_key=idempotency_key)
            return record, True

        # Previous attempt FAILED -> allow re-processing
        record.status = "PROCESSING"
        record.expires_at = expires_at
        await session.flush()
        return record, False

    # SQLite / non-Postgres path for brand-new record
    new_record = IdempotencyRecord(
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        status="PROCESSING",
        expires_at=expires_at,
    )
    session.add(new_record)
    try:
        await session.flush()
        return new_record, False
    except IntegrityError:
        await session.rollback()
        raise IdempotencyConflictError(
            f"A request with idempotency key '{idempotency_key}' is currently being processed."
        )


async def complete_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    status_code: int,
    response_body: dict[str, Any],
) -> None:
    """Store the final response for subsequent idempotent replay requests."""
    stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record:
        record.status = "COMPLETED"
        record.response_status_code = status_code
        record.response_body = response_body
        await session.flush()


async def mark_idempotency_failed(
    session: AsyncSession,
    idempotency_key: str,
) -> None:
    """Mark idempotency record as FAILED so that clients can safely retry."""
    stmt = select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == idempotency_key)
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record:
        record.status = "FAILED"
        await session.flush()
