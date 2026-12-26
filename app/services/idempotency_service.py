import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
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


def _owner_filter(owner_id: str | None):
    return IdempotencyRecord.owner_id.is_(None) if owner_id is None else IdempotencyRecord.owner_id == owner_id


async def lookup_idempotency(
    session: AsyncSession,
    idempotency_key: str,
    request_hash: str,
    owner_id: str | None = None,
) -> IdempotencyRecord | None:
    """
    Read-only lookup for an active idempotency record scoped to owner_id:
    - COMPLETED + matching hash -> returns record (for replay)
    - Active + mismatched hash -> raises IdempotencyPayloadMismatchError
    - Active + PROCESSING -> raises IdempotencyConflictError
    - Missing / expired / FAILED -> returns None
    """
    now = datetime.now(UTC)
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.idempotency_key == idempotency_key,
        _owner_filter(owner_id),
    )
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
    owner_id: str | None = None,
) -> tuple[IdempotencyRecord, bool]:
    """
    Atomically checks or claims an idempotency record inside the active DB transaction,
    scoped to owner_id (NULL for unscoped machine credentials).
    On PostgreSQL, uses INSERT ... ON CONFLICT DO NOTHING targeting the matching partial
    unique index so concurrent racers serialize cleanly without raising IntegrityError 500s.
    """
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=ttl_hours)
    dialect_name = session.get_bind().dialect.name if session.get_bind() is not None else ""

    if dialect_name == "postgresql":
        conflict_cols = ["idempotency_key"] if owner_id is None else ["owner_id", "idempotency_key"]
        conflict_where = text("owner_id IS NULL") if owner_id is None else text("owner_id IS NOT NULL")
        insert_stmt = (
            pg_insert(IdempotencyRecord)
            .values(
                id=uuid7_gen(),
                owner_id=owner_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                status="PROCESSING",
                expires_at=expires_at,
            )
            .on_conflict_do_nothing(
                index_elements=conflict_cols,
                index_where=conflict_where,
            )
            .returning(IdempotencyRecord.id)
        )
        inserted_id = (await session.execute(insert_stmt)).scalar_one_or_none()
        if inserted_id is not None:
            record = await session.get(IdempotencyRecord, inserted_id)
            return record, False

        # Existing record won the unique slot — lock/inspect it cleanly
        stmt = (
            select(IdempotencyRecord)
            .where(
                IdempotencyRecord.idempotency_key == idempotency_key,
                _owner_filter(owner_id),
            )
            .with_for_update()
        )
        record = (await session.execute(stmt)).scalar_one_or_none()
    else:
        stmt = select(IdempotencyRecord).where(
            IdempotencyRecord.idempotency_key == idempotency_key,
            _owner_filter(owner_id),
        )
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
        owner_id=owner_id,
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
    owner_id: str | None = None,
) -> None:
    """Store the final response for subsequent idempotent replay requests."""
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.idempotency_key == idempotency_key,
        _owner_filter(owner_id),
    )
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record:
        record.status = "COMPLETED"
        record.response_status_code = status_code
        record.response_body = response_body
        await session.flush()


async def mark_idempotency_failed(
    session: AsyncSession,
    idempotency_key: str,
    owner_id: str | None = None,
) -> None:
    """Mark idempotency record as FAILED so that clients can safely retry."""
    stmt = select(IdempotencyRecord).where(
        IdempotencyRecord.idempotency_key == idempotency_key,
        _owner_filter(owner_id),
    )
    record = (await session.execute(stmt)).scalar_one_or_none()
    if record:
        record.status = "FAILED"
        await session.flush()
