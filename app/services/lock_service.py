import asyncio
import secrets
import uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.logging import logger

LUA_ACQUIRE_LOCK = """
if redis.call("set", KEYS[1], ARGV[1], "NX", "PX", ARGV[2]) then
    return 1
else
    return 0
end
"""

LUA_RELEASE_LOCK = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""


class LockAcquisitionError(Exception):
    """Raised when a distributed lock cannot be acquired within timeout."""
    pass


class DistributedLock:
    """
    Redlock-compatible single-instance distributed lock with atomic Lua release.
    Guarantees only the token owner can release the lock (prevents unlocking after TTL expiry).
    Fails open to PostgreSQL row locks when Redis is unreachable (logs a structured warning).
    """

    def __init__(
        self,
        redis: Redis,
        key: str,
        ttl_ms: int = 30_000,
        acquire_timeout_ms: int = 5_000,
        retry_delay_ms: int = 50,
    ):
        self._redis = redis
        self._key = f"lock:{key}"
        self._token = secrets.token_hex(32)
        self._ttl_ms = ttl_ms
        self._acquire_timeout_ms = acquire_timeout_ms
        self._retry_delay_ms = retry_delay_ms
        self._acquired = False
        self._failed_open = False

    async def acquire(self) -> bool:
        start_time = asyncio.get_event_loop().time()
        timeout_seconds = self._acquire_timeout_ms / 1000.0
        retry_seconds = self._retry_delay_ms / 1000.0

        while True:
            # Atomic set with NX and PX (RedisError propagates to caller for explicit fail-open handling)
            acquired = await self._redis.eval(
                LUA_ACQUIRE_LOCK,
                1,
                self._key,
                self._token,
                str(self._ttl_ms),
            )
            if acquired == 1:
                self._acquired = True
                return True

            elapsed = asyncio.get_event_loop().time() - start_time
            if elapsed >= timeout_seconds:
                return False

            await asyncio.sleep(retry_seconds)

    async def release(self) -> bool:
        if not self._acquired:
            return False
        try:
            result = await self._redis.eval(
                LUA_RELEASE_LOCK,
                1,
                self._key,
                self._token,
            )
            self._acquired = False
            return bool(result == 1)
        except (RedisError, OSError) as exc:
            self._acquired = False
            logger.warning("redis_lock_release_failed", key=self._key, error=str(exc))
            return False

    async def __aenter__(self) -> DistributedLock:
        try:
            acquired = await self.acquire()
        except (RedisError, OSError) as exc:
            self._failed_open = True
            self._acquired = False
            logger.warning("redis_lock_fail_open", key=self._key, error=str(exc))
            return self
        if not acquired:
            logger.error("lock_acquisition_failed", key=self._key)
            raise LockAcquisitionError(f"Could not acquire lock for {self._key} within timeout")
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        if not self._failed_open:
            await self.release()


@asynccontextmanager
async def acquire_account_locks(
    redis: Redis,
    account_ids: Sequence[uuid.UUID],
    ttl_ms: int = 30_000,
) -> AsyncGenerator[list[DistributedLock]]:
    """
    Acquire locks on all accounts in ASCENDING UUID order.
    If Redis is unreachable, logs a structured warning and fails open to
    PostgreSQL SELECT ... FOR UPDATE (also ordered ASC by account UUID).
    """
    sorted_ids = sorted({str(a_id) for a_id in account_ids})
    locks: list[DistributedLock] = []

    try:
        for acc_id_str in sorted_ids:
            lock = DistributedLock(
                redis=redis,
                key=f"account:{acc_id_str}",
                ttl_ms=ttl_ms,
            )
            try:
                acquired = await lock.acquire()
            except (RedisError, OSError) as exc:
                logger.warning(
                    "redis_account_locks_fail_open",
                    account_ids=sorted_ids,
                    failed_at=acc_id_str,
                    error=str(exc),
                )
                break
            if not acquired:
                logger.error("account_lock_timeout", account_id=acc_id_str)
                raise LockAcquisitionError(
                    f"Could not acquire distributed lock for account '{acc_id_str}' within timeout."
                )
            locks.append(lock)
        yield locks
    finally:
        for lock in reversed(locks):
            await lock.release()
