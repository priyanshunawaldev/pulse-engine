import base64
import binascii
import secrets
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from redis.asyncio import Redis
from sqlalchemy import exists, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.logging import logger
from app.models.account import Account, AccountStatus
from app.models.transaction import LedgerEntry, Transaction, TransactionStatus
from app.schemas.account import (
    AccountCreateSchema,
    AccountListResponseSchema,
    AccountResponseSchema,
    LedgerEntryListResponseSchema,
    LedgerEntryResponseSchema,
)
from app.schemas.transaction import (
    EntryCreateSchema,
    TransactionCreateSchema,
    TransactionListResponseSchema,
    TransactionResponseSchema,
)
from app.services.idempotency_service import (
    check_or_create_idempotency,
    complete_idempotency,
    compute_request_hash,
    lookup_idempotency,
)
from app.services.lock_service import DistributedLock, acquire_account_locks


class LedgerError(Exception):
    """Base exception for ledger operations."""
    pass


class AccountNotFoundError(LedgerError):
    """Raised when an account ID does not exist."""
    pass


class AccountClosedError(LedgerError):
    """Raised when attempting an operation on a CLOSED or FROZEN account."""
    pass


class InsufficientFundsError(LedgerError):
    """Raised when debiting an account would result in a negative balance."""
    pass


class CurrencyMismatchError(LedgerError):
    """Raised when accounts in a transaction have different currencies."""
    pass


class DoubleEntryInvariantError(LedgerError):
    """Raised when sum(amount) across all entries in a transaction != 0."""
    pass


class TransactionNotFoundError(LedgerError):
    """Raised when transaction ID does not exist."""
    pass


class TransactionAlreadyReversedError(LedgerError):
    """Raised when attempting to reverse an already reversed, failed, or reversal transaction."""
    pass


class InvalidCursorError(LedgerError):
    """Raised when a pagination cursor is malformed."""
    pass


def encode_cursor(record_id: uuid.UUID) -> str:
    """Encode time-sortable UUIDv7 into base64 cursor."""
    return base64.urlsafe_b64encode(str(record_id).encode("utf-8")).decode("utf-8")


def decode_cursor(cursor: str) -> uuid.UUID:
    """Decode cursor string into UUIDv7, raising InvalidCursorError on malformed input."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("utf-8")).decode("utf-8")
        if "|" in raw:
            raw = raw.split("|")[-1]
        return uuid.UUID(raw)
    except (binascii.Error, UnicodeDecodeError, ValueError, TypeError) as exc:
        raise InvalidCursorError("Invalid pagination cursor.") from exc


def _best_effort_dispatch_webhooks(delivery_ids: list[str]) -> None:
    """Post-commit best-effort enqueue to Celery; Beat outbox relay recovers any failures."""
    if not delivery_ids:
        return
    from app.workers.tasks import dispatch_webhook

    for d_id in delivery_ids:
        try:
            dispatch_webhook.delay(d_id)
        except Exception as exc:
            logger.warning("webhook_dispatch_enqueue_deferred", delivery_id=d_id, error=str(exc))


def _is_postgres(session: AsyncSession) -> bool:
    bind = session.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


# ---------------------------------------------------------
# Account Management Service
# ---------------------------------------------------------


async def create_account(
    session: AsyncSession,
    payload: AccountCreateSchema,
    owner_id: str | None = None,
) -> AccountResponseSchema:
    """Create a new financial ledger account with 0 or initial positive balance."""
    random_part = secrets.token_hex(6).upper()
    acc_num = f"ACC-{payload.currency.upper()}-{random_part}"

    account = Account(
        account_number=acc_num,
        owner_name=payload.owner_name,
        owner_id=owner_id,
        currency=payload.currency.upper(),
        initial_balance=payload.initial_balance,
        balance=payload.initial_balance,
        status=AccountStatus.ACTIVE,
    )
    session.add(account)
    await session.commit()
    await session.refresh(account)

    logger.info("account_created", account_id=str(account.id), account_number=acc_num, balance=str(account.balance))
    return AccountResponseSchema.model_validate(account)


async def get_account(
    session: AsyncSession,
    account_id: uuid.UUID,
    owner_id: str | None = None,
) -> AccountResponseSchema:
    """Fetch an account by UUID."""
    stmt = select(Account).where(Account.id == account_id)
    if owner_id is not None:
        stmt = stmt.where(Account.owner_id == owner_id)
    account = (await session.execute(stmt)).scalar_one_or_none()
    if not account:
        raise AccountNotFoundError(f"Account with ID '{account_id}' was not found.")
    return AccountResponseSchema.model_validate(account)


async def list_accounts(
    session: AsyncSession,
    limit: int = 20,
    cursor: str | None = None,
    owner_id: str | None = None,
) -> AccountListResponseSchema:
    """List accounts using UUIDv7 cursor-based pagination."""
    stmt = select(Account).order_by(Account.id.desc()).limit(limit + 1)
    if owner_id is not None:
        stmt = stmt.where(Account.owner_id == owner_id)

    if cursor:
        cursor_id = decode_cursor(cursor)
        stmt = stmt.where(Account.id < cursor_id)

    accounts = list((await session.execute(stmt)).scalars().all())

    has_more = len(accounts) > limit
    items = accounts[:limit]

    next_cursor = encode_cursor(items[-1].id) if has_more and items else None

    return AccountListResponseSchema(
        items=[AccountResponseSchema.model_validate(a) for a in items],
        next_cursor=next_cursor,
        has_more=has_more,
    )


async def close_account(
    session: AsyncSession,
    account_id: uuid.UUID,
    owner_id: str | None = None,
) -> AccountResponseSchema:
    """Soft-close an account. Audit trail is strictly preserved."""
    stmt = select(Account).where(Account.id == account_id)
    if owner_id is not None:
        stmt = stmt.where(Account.owner_id == owner_id)
    account = (await session.execute(stmt)).scalar_one_or_none()
    if not account:
        raise AccountNotFoundError(f"Account with ID '{account_id}' was not found.")

    account.status = AccountStatus.CLOSED
    await session.commit()
    await session.refresh(account)

    logger.info("account_closed", account_id=str(account.id))
    return AccountResponseSchema.model_validate(account)


async def list_account_ledger(
    session: AsyncSession,
    account_id: uuid.UUID,
    limit: int = 50,
    cursor: str | None = None,
) -> LedgerEntryListResponseSchema:
    """Get paginated ledger audit trail for a specific account using UUIDv7 cursor."""
    stmt = (
        select(LedgerEntry)
        .where(LedgerEntry.account_id == account_id)
        .order_by(LedgerEntry.id.desc())
        .limit(limit + 1)
    )

    if cursor:
        cursor_id = decode_cursor(cursor)
        stmt = stmt.where(LedgerEntry.id < cursor_id)

    entries = list((await session.execute(stmt)).scalars().all())

    has_more = len(entries) > limit
    items = entries[:limit]

    next_cursor = encode_cursor(items[-1].id) if has_more and items else None

    return LedgerEntryListResponseSchema(
        items=[LedgerEntryResponseSchema.model_validate(e) for e in items],
        next_cursor=next_cursor,
        has_more=has_more,
    )


# ---------------------------------------------------------
# Internal Single-Transaction Posting Core
# ---------------------------------------------------------


async def _validate_and_apply_entries(
    session: AsyncSession,
    payload: TransactionCreateSchema,
    *,
    reversed_transaction_id: uuid.UUID | None = None,
    outbox_event_type: str = "transaction.completed",
    owner_id: str | None = None,
) -> tuple[TransactionResponseSchema, list[str]]:
    """
    Executes inside caller's active Postgres transaction (no Redis/network I/O):
    1. Lock involved accounts in strict ASC UUID order (FOR UPDATE on Postgres).
    2. Validate active status, matching currency, zero-sum, non-negative balances.
    3. Insert Transaction, LedgerEntry rows, update Account balances.
    4. If reversing, conditionally transition original tx COMPLETED -> REVERSED.
    5. Complete idempotency record and insert webhook outbox rows BEFORE commit.
    """
    account_ids = [entry.account_id for entry in payload.entries]

    stmt = select(Account).where(Account.id.in_(account_ids)).order_by(Account.id.asc())
    if _is_postgres(session):
        stmt = stmt.with_for_update()

    accounts_list = list((await session.execute(stmt)).scalars().all())
    accounts_by_id = {acc.id: acc for acc in accounts_list}

    for a_id in account_ids:
        acc = accounts_by_id.get(a_id)
        if acc is None or (owner_id is not None and acc.owner_id != owner_id):
            raise AccountNotFoundError(f"Account ID '{a_id}' does not exist.")

    for acc in accounts_by_id.values():
        if acc.status != AccountStatus.ACTIVE:
            raise AccountClosedError(
                f"Account '{acc.account_number}' is {acc.status.value}; transactions are prohibited."
            )

    currencies = {acc.currency for acc in accounts_by_id.values()}
    if len(currencies) > 1:
        raise CurrencyMismatchError(
            f"Cross-currency transaction rejected. Involved currencies: {currencies}"
        )

    total_sum = sum((entry.amount for entry in payload.entries), Decimal("0.0000"))
    if total_sum != Decimal("0.0000"):
        raise DoubleEntryInvariantError(
            f"Double-entry violation: entry sum equals {total_sum}, required 0.0000"
        )

    deltas: dict[uuid.UUID, Decimal] = {}
    for entry in payload.entries:
        deltas[entry.account_id] = deltas.get(entry.account_id, Decimal("0.0000")) + entry.amount

    for a_id, delta in deltas.items():
        acc = accounts_by_id[a_id]
        if acc.balance + delta < Decimal("0.0000"):
            raise InsufficientFundsError(
                f"Account '{acc.account_number}' has insufficient funds. Balance: {acc.balance}, Debit: {-delta}"
            )

    tx = Transaction(
        owner_id=owner_id,
        idempotency_key=payload.idempotency_key,
        description=payload.description,
        status=TransactionStatus.COMPLETED,
        reversed_transaction_id=reversed_transaction_id,
        metadata_=payload.metadata,
    )
    session.add(tx)
    try:
        await session.flush()
    except IntegrityError as exc:
        if reversed_transaction_id is not None and "reversed_transaction_id" in str(exc).lower():
            raise TransactionAlreadyReversedError(
                f"Transaction '{reversed_transaction_id}' has already been reversed."
            ) from exc
        raise

    if reversed_transaction_id is not None:
        upd = await session.execute(
            update(Transaction)
            .where(
                Transaction.id == reversed_transaction_id,
                Transaction.status == TransactionStatus.COMPLETED,
            )
            .values(status=TransactionStatus.REVERSED)
        )
        if upd.rowcount != 1:
            raise TransactionAlreadyReversedError(
                f"Transaction '{reversed_transaction_id}' has already been reversed."
            )

    created_entries: list[LedgerEntry] = []
    running_balances: dict[uuid.UUID, Decimal] = {acc.id: acc.balance for acc in accounts_by_id.values()}

    for entry_data in payload.entries:
        current_bal = running_balances[entry_data.account_id]
        new_bal = current_bal + entry_data.amount
        if new_bal < Decimal("0.0000"):
            raise InsufficientFundsError(
                f"Account '{accounts_by_id[entry_data.account_id].account_number}' balance cannot dip below zero during transaction execution."
            )
        running_balances[entry_data.account_id] = new_bal

        entry = LedgerEntry(
            transaction_id=tx.id,
            account_id=entry_data.account_id,
            amount=entry_data.amount,
            entry_type=entry_data.entry_type,
            running_balance=new_bal,
        )
        session.add(entry)
        created_entries.append(entry)

    await session.flush()

    for a_id, final_bal in running_balances.items():
        accounts_by_id[a_id].balance = final_bal

    response_schema = TransactionResponseSchema(
        id=tx.id,
        idempotency_key=tx.idempotency_key,
        description=tx.description,
        status=tx.status,
        metadata=tx.metadata_,
        created_at=tx.created_at or datetime.now(UTC),
        entries=[LedgerEntryResponseSchema.model_validate(e) for e in created_entries],
    )

    await complete_idempotency(
        session=session,
        idempotency_key=payload.idempotency_key,
        status_code=200,
        response_body=response_schema.model_dump(mode="json"),
        owner_id=owner_id,
    )

    # Transactional Outbox: write PENDING webhook delivery rows inside this exact same commit
    from app.workers.tasks import enqueue_webhook_deliveries

    delivery_ids = await enqueue_webhook_deliveries(
        session=session,
        transaction_id=tx.id,
        account_ids=account_ids,
        event_type=outbox_event_type,
    )

    return response_schema, delivery_ids


# ---------------------------------------------------------
# Public Double-Entry Transaction Service
# ---------------------------------------------------------


async def _assert_accounts_owned(
    session: AsyncSession,
    account_ids: list[uuid.UUID],
    owner_id: str,
) -> None:
    """Verify every referenced account exists and is owned by owner_id (raises 404 otherwise)."""
    unique_ids = set(account_ids)
    stmt = select(Account.id).where(Account.id.in_(unique_ids), Account.owner_id == owner_id)
    owned_ids = set((await session.execute(stmt)).scalars().all())
    missing = unique_ids - owned_ids
    if missing:
        missing_id = sorted(missing, key=str)[0]
        raise AccountNotFoundError(f"Account ID '{missing_id}' does not exist.")


async def _transaction_owned_by(
    session: AsyncSession,
    tx: Transaction,
    owner_id: str,
) -> bool:
    """Return True iff tx has at least one ledger entry and every entry account belongs to owner_id."""
    if not tx.entries:
        return False
    account_ids = {entry.account_id for entry in tx.entries}
    stmt = select(Account.id).where(Account.id.in_(account_ids), Account.owner_id == owner_id)
    owned_ids = set((await session.execute(stmt)).scalars().all())
    return owned_ids == account_ids


async def post_transaction(
    session: AsyncSession,
    redis: Redis,
    payload: TransactionCreateSchema,
    owner_id: str | None = None,
) -> tuple[TransactionResponseSchema, bool]:
    """
    Executes an atomic double-entry transaction:
    1. Acquire Redis locks in ASC account UUID order BEFORE opening any DB write transaction.
    2. In ONE single Postgres transaction: claim idempotency (ON CONFLICT DO NOTHING),
       lock accounts ASC FOR UPDATE, write ledger entries & balance snapshots,
       complete idempotency, and enqueue webhook outbox rows.
    3. Commit once (all-or-nothing), then best-effort dispatch Celery webhook tasks.
    """
    request_hash = compute_request_hash(payload.model_dump(mode="json"))
    account_ids = [entry.account_id for entry in payload.entries]

    if len(set(account_ids)) < 2:
        raise DoubleEntryInvariantError(
            "Transaction must involve at least two distinct accounts to preserve double-entry integrity."
        )

    # Check tenant ownership BEFORE checking cached idempotency to prevent cross-tenant key probing
    if owner_id is not None:
        await _assert_accounts_owned(session, account_ids, owner_id)
        await session.rollback()

    # Pre-check cached idempotency before acquiring Redis locks (read-only)
    cached = await lookup_idempotency(session, payload.idempotency_key, request_hash, owner_id=owner_id)
    cached_body = cached.response_body if cached is not None else None
    await session.rollback()
    if cached_body:
        return TransactionResponseSchema.model_validate(cached_body), True

    # Acquire distributed locks BEFORE opening any Postgres write lock/transaction
    async with acquire_account_locks(redis, account_ids):
        try:
            record, is_cached = await check_or_create_idempotency(
                session=session,
                idempotency_key=payload.idempotency_key,
                request_hash=request_hash,
                owner_id=owner_id,
            )
            if is_cached and record.response_body:
                cached_resp = TransactionResponseSchema.model_validate(record.response_body)
                await session.rollback()
                return cached_resp, True

            response_schema, delivery_ids = await _validate_and_apply_entries(
                session=session,
                payload=payload,
                outbox_event_type="transaction.completed",
                owner_id=owner_id,
            )
        except Exception:
            await session.rollback()
            raise

        # Single atomic commit OUTSIDE the rollback handler so post-commit errors never
        # attempt rollback on an already-committed session.
        await session.commit()

    logger.info("transaction_completed", transaction_id=str(response_schema.id), idempotency_key=payload.idempotency_key)
    _best_effort_dispatch_webhooks(delivery_ids)
    return response_schema, False


async def get_transaction(
    session: AsyncSession,
    transaction_id: uuid.UUID,
    owner_id: str | None = None,
) -> TransactionResponseSchema:
    """Fetch a transaction with all ledger entries."""
    stmt = (
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .where(Transaction.id == transaction_id)
    )
    tx = (await session.execute(stmt)).scalar_one_or_none()
    if not tx:
        raise TransactionNotFoundError(f"Transaction ID '{transaction_id}' was not found.")
    if owner_id is not None and not await _transaction_owned_by(session, tx, owner_id):
        raise TransactionNotFoundError(f"Transaction ID '{transaction_id}' was not found.")

    return TransactionResponseSchema(
        id=tx.id,
        idempotency_key=tx.idempotency_key,
        description=tx.description,
        status=tx.status,
        metadata=tx.metadata_,
        created_at=tx.created_at,
        entries=[LedgerEntryResponseSchema.model_validate(e) for e in tx.entries],
    )


async def list_transactions(
    session: AsyncSession,
    limit: int = 20,
    cursor: str | None = None,
    owner_id: str | None = None,
) -> TransactionListResponseSchema:
    """List transactions using UUIDv7 cursor-based pagination."""
    stmt = (
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .order_by(Transaction.id.desc())
        .limit(limit + 1)
    )
    if owner_id is not None:
        has_owned_leg = exists(
            select(LedgerEntry.id)
            .join(Account, LedgerEntry.account_id == Account.id)
            .where(LedgerEntry.transaction_id == Transaction.id, Account.owner_id == owner_id)
        )
        has_foreign_leg = exists(
            select(LedgerEntry.id)
            .join(Account, LedgerEntry.account_id == Account.id)
            .where(
                LedgerEntry.transaction_id == Transaction.id,
                or_(Account.owner_id.is_(None), Account.owner_id != owner_id),
            )
        )
        stmt = stmt.where(has_owned_leg, ~has_foreign_leg)

    if cursor:
        cursor_id = decode_cursor(cursor)
        stmt = stmt.where(Transaction.id < cursor_id)

    txs = list((await session.execute(stmt)).scalars().all())

    has_more = len(txs) > limit
    items = txs[:limit]
    next_cursor = encode_cursor(items[-1].id) if has_more and items else None

    return TransactionListResponseSchema(
        items=[
            TransactionResponseSchema(
                id=tx.id,
                idempotency_key=tx.idempotency_key,
                description=tx.description,
                status=tx.status,
                metadata=tx.metadata_,
                created_at=tx.created_at,
                entries=[LedgerEntryResponseSchema.model_validate(e) for e in tx.entries],
            )
            for tx in items
        ],
        next_cursor=next_cursor,
        has_more=has_more,
    )


async def reverse_transaction(
    session: AsyncSession,
    redis: Redis,
    transaction_id: uuid.UUID,
    idempotency_key: str | None = None,
    owner_id: str | None = None,
) -> TransactionResponseSchema:
    """
    Atomically reverse a completed transaction in ONE single DB transaction:
    - Explicit client Idempotency-Key replays 200 on matching request_hash (409 on mismatch).
    - Keyless or different-key duplicate reversals always return 409 Conflict.
    - Reversing a reversal (reversed_transaction_id IS NOT NULL) returns 409 Conflict.
    - Recipient lacking funds to return returns 422 Unprocessable Content.
    - Redis locks are acquired ONLY while no Postgres lock is held (fail-open to Postgres).
    """
    reversal_request_hash = compute_request_hash({"original_transaction_id": str(transaction_id)})

    # 1. For unscoped callers, fast-path explicit Idempotency-Key replay/mismatch check BEFORE locks
    if idempotency_key and owner_id is None:
        cached = await lookup_idempotency(session, idempotency_key, reversal_request_hash, owner_id=None)
        cached_body = cached.response_body if cached is not None else None
        await session.rollback()
        if cached_body:
            return TransactionResponseSchema.model_validate(cached_body)

    # 2. Unlocked read to discover account IDs, verify tenant ownership, and fail fast before Redis locks
    peek_stmt = (
        select(Transaction)
        .options(selectinload(Transaction.entries))
        .where(Transaction.id == transaction_id)
    )
    peek_tx = (await session.execute(peek_stmt)).scalar_one_or_none()
    if peek_tx is None:
        await session.rollback()
        raise TransactionNotFoundError(f"Transaction '{transaction_id}' was not found.")
    if owner_id is not None and not await _transaction_owned_by(session, peek_tx, owner_id):
        await session.rollback()
        raise TransactionNotFoundError(f"Transaction '{transaction_id}' was not found.")
    account_ids = [entry.account_id for entry in peek_tx.entries]
    peek_is_reversal = peek_tx.reversed_transaction_id is not None
    peek_status = peek_tx.status
    await session.rollback()  # Guarantee zero open Postgres locks while waiting on Redis

    if idempotency_key and owner_id is not None:
        cached = await lookup_idempotency(session, idempotency_key, reversal_request_hash, owner_id=owner_id)
        cached_body = cached.response_body if cached is not None else None
        await session.rollback()
        if cached_body:
            return TransactionResponseSchema.model_validate(cached_body)

    if peek_is_reversal:
        raise TransactionAlreadyReversedError(
            f"Transaction '{transaction_id}' is itself a reversal and cannot be reversed."
        )
    if peek_status != TransactionStatus.COMPLETED:
        if peek_status == TransactionStatus.REVERSED and idempotency_key:
            rechecked = await lookup_idempotency(session, idempotency_key, reversal_request_hash, owner_id=owner_id)
            rechecked_body = rechecked.response_body if rechecked is not None else None
            await session.rollback()
            if rechecked_body:
                return TransactionResponseSchema.model_validate(rechecked_body)
        raise TransactionAlreadyReversedError(
            f"Transaction '{transaction_id}' cannot be reversed (status={peek_status.value})."
        )

    # 3. Acquire Redis locks (fail-open to Postgres row locks if Redis is down)
    async with DistributedLock(redis, f"reversal:{transaction_id}"):
        async with acquire_account_locks(redis, account_ids):
            try:
                # 4. Single Postgres tx: lock original_tx FOR UPDATE FIRST, then accounts ASC
                lock_stmt = (
                    select(Transaction)
                    .options(selectinload(Transaction.entries))
                    .where(Transaction.id == transaction_id)
                    .execution_options(populate_existing=True)
                )
                if _is_postgres(session):
                    lock_stmt = lock_stmt.with_for_update()

                original_tx = (await session.execute(lock_stmt)).scalar_one_or_none()
                if not original_tx:
                    raise TransactionNotFoundError(f"Transaction '{transaction_id}' was not found.")
                if owner_id is not None and not await _transaction_owned_by(session, original_tx, owner_id):
                    raise TransactionNotFoundError(f"Transaction '{transaction_id}' was not found.")
                # Check explicit caller idempotency key FIRST under the row lock so a concurrent
                # same-key retry replays 200 (and mismatched key returns 409) before status=REVERSED.
                if idempotency_key:
                    replayed = await lookup_idempotency(session, idempotency_key, reversal_request_hash, owner_id=owner_id)
                    if replayed is not None and replayed.response_body:
                        replayed_resp = TransactionResponseSchema.model_validate(replayed.response_body)
                        await session.rollback()
                        return replayed_resp

                if original_tx.reversed_transaction_id is not None:
                    raise TransactionAlreadyReversedError(
                        f"Transaction '{transaction_id}' is itself a reversal and cannot be reversed."
                    )
                if original_tx.status == TransactionStatus.REVERSED:
                    raise TransactionAlreadyReversedError(
                        f"Transaction '{transaction_id}' has already been reversed."
                    )
                if original_tx.status != TransactionStatus.COMPLETED:
                    raise TransactionAlreadyReversedError(
                        f"Cannot reverse transaction '{transaction_id}' with status {original_tx.status.value}."
                    )

                # Explicit caller key enables replay; keyless attempts get unique keys so
                # duplicate keyless retries ALWAYS return 409 instead of replaying 200.
                effective_key = idempotency_key or f"rev:{transaction_id}:{uuid.uuid4().hex}"
                record, is_cached = await check_or_create_idempotency(
                    session=session,
                    idempotency_key=effective_key,
                    request_hash=reversal_request_hash,
                    owner_id=owner_id,
                )
                if is_cached and record.response_body:
                    cached_rev_resp = TransactionResponseSchema.model_validate(record.response_body)
                    await session.rollback()
                    return cached_rev_resp

                reversal_entries: list[EntryCreateSchema] = []
                for entry in original_tx.entries:
                    inverted_amount = -entry.amount
                    inverted_type = "CREDIT" if inverted_amount > Decimal("0") else "DEBIT"
                    reversal_entries.append(
                        EntryCreateSchema(
                            account_id=entry.account_id,
                            amount=inverted_amount,
                            entry_type=inverted_type,
                        )
                    )

                reversal_payload = TransactionCreateSchema(
                    idempotency_key=effective_key,
                    description=f"Reversal of Transaction {original_tx.id}",
                    entries=reversal_entries,
                    metadata={"original_transaction_id": str(original_tx.id)},
                )

                reversal_resp, delivery_ids = await _validate_and_apply_entries(
                    session=session,
                    payload=reversal_payload,
                    reversed_transaction_id=original_tx.id,
                    outbox_event_type="transaction.reversed",
                    owner_id=owner_id,
                )
            except Exception:
                await session.rollback()
                raise

            # Single atomic commit outside rollback handler
            await session.commit()

    logger.info(
        "transaction_reversed",
        original_transaction_id=str(transaction_id),
        reversal_id=str(reversal_resp.id),
    )
    _best_effort_dispatch_webhooks(delivery_ids)
    return reversal_resp
