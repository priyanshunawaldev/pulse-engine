import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin_key
from app.core.config import settings
from app.core.database import get_db
from app.core.logging import logger
from app.core.redis import get_redis_dep
from app.core.security import (
    check_rate_limit,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_api_key,
    hash_client_secret,
    verify_client_secret,
)
from app.models.auth import APIKeyRecord, ClientRecord
from app.schemas.auth import (
    APIKeyCreateSchema,
    APIKeyResponseSchema,
    ClientCreateResponseSchema,
    ClientCreateSchema,
    RefreshTokenRequestSchema,
    TokenRequestSchema,
    TokenResponseSchema,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])


async def _enforce_auth_rate_limit(request: Request, redis: Redis, scope: str) -> None:
    """Protect unauthenticated token endpoints against credential stuffing bots."""
    client_host = request.client.host if request.client else "unknown"
    identifier = f"auth:{scope}:{client_host}"
    try:
        allowed, remaining = await check_rate_limit(
            redis=redis,
            identifier=identifier,
            capacity=settings.AUTH_RATE_LIMIT_REQUESTS,
            refill_rate=settings.AUTH_RATE_LIMIT_REQUESTS / settings.AUTH_RATE_LIMIT_WINDOW_SECONDS,
        )
    except (RedisError, OSError) as exc:
        logger.warning("redis_auth_rate_limit_fail_open", identifier=identifier, error=str(exc))
        return
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many authentication attempts. Remaining capacity: {remaining} tokens.",
            headers={"Retry-After": "1"},
        )


@router.post("/token", response_model=TokenResponseSchema, summary="Obtain JWT access & refresh tokens")
async def obtain_token(
    request: Request,
    payload: TokenRequestSchema,
    session: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis_dep),
) -> TokenResponseSchema:
    """Client credentials flow: exchanges client_id and client_secret for JWT access and refresh tokens."""
    await _enforce_auth_rate_limit(request, redis, "token")
    stmt = select(ClientRecord).where(
        ClientRecord.client_id == payload.client_id,
        ClientRecord.is_active.is_(True),
    )
    result = await session.execute(stmt)
    client = result.scalar_one_or_none()

    is_valid = False
    if client:
        is_valid = verify_client_secret(payload.client_secret, client.client_secret_hash)
    else:
        # Constant-time dummy verification to mitigate client enumeration timing attacks
        dummy_hash = hash_client_secret("dummy_client_secret_for_timing_mitigation")
        verify_client_secret(payload.client_secret, dummy_hash)

    if not is_valid or not client:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid client credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token({"sub": client.client_id, "name": client.name})
    refresh_token = create_refresh_token({"sub": client.client_id})

    return TokenResponseSchema(
        access_token=access_token,
        refresh_token=refresh_token,
        token_type="bearer",
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/refresh", response_model=TokenResponseSchema, summary="Refresh JWT access token")
async def refresh_access_token(
    request: Request,
    payload: RefreshTokenRequestSchema,
    redis: Redis = Depends(get_redis_dep),
) -> TokenResponseSchema:
    """Refreshes an expired access token using a valid refresh token."""
    await _enforce_auth_rate_limit(request, redis, "refresh")
    try:
        decoded = decode_token(payload.refresh_token)
        if decoded.get("type") != "refresh":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Token provided is not a refresh token.",
            )
        sub = decoded.get("sub")
        if not sub:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token payload.")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token.",
        )

    access_token = create_access_token({"sub": sub})
    new_refresh_token = create_refresh_token({"sub": sub})

    return TokenResponseSchema(
        access_token=access_token,
        refresh_token=new_refresh_token,
        token_type="bearer",
        expires_in=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
    )


@router.post("/api-keys", response_model=APIKeyResponseSchema, status_code=status.HTTP_201_CREATED, summary="Generate API Key")
async def generate_api_key(
    payload: APIKeyCreateSchema,
    session: AsyncSession = Depends(get_db),
    _: None = Depends(require_admin_key),
) -> APIKeyResponseSchema:
    """Generate a new API key. Raw key is returned once; subsequent lookups use keyed HMAC-SHA256."""
    raw_key = f"pk_live_{secrets.token_urlsafe(32)}"
    key_hash = hash_api_key(raw_key)

    record = APIKeyRecord(
        key_hash=key_hash,
        name=payload.name,
        is_active=True,
    )
    session.add(record)
    await session.commit()
    await session.refresh(record)

    return APIKeyResponseSchema(
        id=record.id,
        name=record.name,
        api_key=raw_key,
        created_at=record.created_at,
    )


@router.post("/clients", response_model=ClientCreateResponseSchema, status_code=status.HTTP_201_CREATED, summary="Register OAuth Client")
async def register_client(
    payload: ClientCreateSchema,
    session: AsyncSession = Depends(get_db),
    _: None = Depends(require_admin_key),
) -> ClientCreateResponseSchema:
    """Register a new OAuth client for client_credentials JWT authentication."""
    client_id = f"client_{secrets.token_hex(8)}"
    client_secret = f"sec_{secrets.token_urlsafe(24)}"
    secret_hash = hash_client_secret(client_secret)

    client = ClientRecord(
        client_id=client_id,
        client_secret_hash=secret_hash,
        name=payload.name,
        is_active=True,
    )
    session.add(client)
    await session.commit()
    await session.refresh(client)

    return ClientCreateResponseSchema(
        id=client.id,
        client_id=client.client_id,
        client_secret=client_secret,
        name=client.name,
        created_at=client.created_at,
    )
