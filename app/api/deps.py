import asyncio
import secrets
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.logging import logger
from app.core.redis import get_redis_dep
from app.core.security import (
    api_key_hmac_lookup_hashes,
    api_key_legacy_lookup_hashes,
    check_rate_limit,
    decode_clerk_token,
    decode_token,
)
from app.models.auth import APIKeyRecord

MIN_ADMIN_KEY_LENGTH = 32
MAX_API_KEY_LENGTH = 256

bearer_scheme = HTTPBearer(auto_error=False)
api_key_header_scheme = APIKeyHeader(name="X-API-Key", auto_error=False)
admin_api_key_scheme = APIKeyHeader(name="X-Admin-Key", auto_error=False)


class AuthContext:
    def __init__(
        self,
        auth_type: str,
        identifier: str,
        details: dict[str, Any] | None = None,
    ):
        self.auth_type = auth_type  # "api_key" | "jwt" | "clerk_jwt"
        self.identifier = identifier
        self.details = details or {}

    @property
    def scoped_owner_id(self) -> str | None:
        """Return owner identifier for tenant-scoped Clerk sessions; None for unscoped machine credentials."""
        return self.identifier if self.auth_type == "clerk_jwt" else None


def require_admin_key(
    x_admin_key: Annotated[str | None, Security(admin_api_key_scheme)] = None,
) -> None:
    """
    Fail-closed admin authentication for credential provisioning endpoints.
    Requires ADMIN_API_KEY configured with at least 32 non-whitespace characters.
    No fallback to standard API keys or JWT bearer tokens.
    """
    configured = settings.ADMIN_API_KEY
    if not configured or len("".join(configured.split())) < MIN_ADMIN_KEY_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Admin provisioning is disabled: ADMIN_API_KEY is missing or shorter than 32 characters.",
        )

    if not x_admin_key or not secrets.compare_digest(x_admin_key, configured):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid admin credentials.",
            headers={"WWW-Authenticate": "X-Admin-Key"},
        )


async def get_current_auth(
    x_api_key: Annotated[str | None, Security(api_key_header_scheme)] = None,
    bearer_creds: Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)] = None,
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis_dep),
) -> AuthContext:
    """
    Dual Authentication dependency:
    Accepts either machine-to-machine API Key ('X-API-Key')
    or human/application JWT Bearer ('Authorization: Bearer ...').
    Applies per-principal Redis token bucket rate limiting (fails open with warning if Redis is unreachable).
    """
    auth_ctx: AuthContext | None = None

    # 1. Check API Key (reject oversized keys before any hashing or DB query)
    if x_api_key:
        if len(x_api_key) > MAX_API_KEY_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid authentication credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        fast_candidates = api_key_hmac_lookup_hashes(x_api_key)
        stmt = select(APIKeyRecord).where(
            APIKeyRecord.key_hash.in_(fast_candidates),
            APIKeyRecord.is_active.is_(True),
        )
        record = (await session.execute(stmt)).scalar_one_or_none()
        matched_candidates = fast_candidates

        if record is None and settings.ALLOW_LEGACY_API_KEY_HASHES:
            legacy_candidates = await asyncio.to_thread(api_key_legacy_lookup_hashes, x_api_key)
            stmt = select(APIKeyRecord).where(
                APIKeyRecord.key_hash.in_(legacy_candidates),
                APIKeyRecord.is_active.is_(True),
            )
            record = (await session.execute(stmt)).scalar_one_or_none()
            matched_candidates = legacy_candidates

        if record and any(secrets.compare_digest(record.key_hash, candidate) for candidate in matched_candidates):
            auth_ctx = AuthContext(
                auth_type="api_key",
                identifier=f"apikey:{record.id}",
                details={"key_id": str(record.id), "name": record.name},
            )

    # 2. Check JWT Bearer (explicit alg dispatch — no cross-algorithm fallback)
    if not auth_ctx and bearer_creds and bearer_creds.credentials:
        token = bearer_creds.credentials
        try:
            alg = jwt.get_unverified_header(token).get("alg")
            if alg in {"HS256", "HS384", "HS512"} and alg == settings.JWT_ALGORITHM:
                payload = decode_token(token)
                sub = payload.get("sub")
                if sub and payload.get("type") == "access":
                    auth_ctx = AuthContext(
                        auth_type="jwt",
                        identifier=f"jwt:{sub}",
                        details=payload,
                    )
            elif alg == "RS256":
                payload = await decode_clerk_token(token)
                sub = payload.get("sub")
                if sub:
                    auth_ctx = AuthContext(
                        auth_type="clerk_jwt",
                        identifier=f"clerk:{sub}",
                        details=payload,
                    )
            else:
                raise ValueError(f"Unsupported JWT algorithm: {alg!r}")
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired authentication credentials.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    if not auth_ctx:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication. Provide 'X-API-Key' or 'Authorization: Bearer <token>'.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 3. Apply Redis Token Bucket Rate Limiting (fail open on Redis outage with structured warning)
    try:
        is_allowed, remaining = await check_rate_limit(
            redis=redis,
            identifier=auth_ctx.identifier,
            capacity=settings.RATE_LIMIT_REQUESTS,
            refill_rate=settings.RATE_LIMIT_REQUESTS / settings.RATE_LIMIT_WINDOW_SECONDS,
        )
    except (RedisError, OSError) as exc:
        logger.warning(
            "redis_rate_limit_fail_open",
            identifier=auth_ctx.identifier,
            error=str(exc),
        )
        return auth_ctx

    if not is_allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded. Remaining capacity: {remaining} tokens.",
            headers={"Retry-After": "1"},
        )

    return auth_ctx
