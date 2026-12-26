import asyncio
import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from jwt import PyJWKClient
from redis.asyncio import Redis

from app.core.config import settings

# Lua Script for Atomic Token Bucket Rate Limiting
LUA_TOKEN_BUCKET = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])

local last_tokens = tonumber(redis.call('HGET', key, 'tokens'))
local last_refreshed = tonumber(redis.call('HGET', key, 'last_refreshed'))

if last_tokens == nil then
    last_tokens = capacity
    last_refreshed = now
end

local delta = math.max(0, now - last_refreshed)
local filled_tokens = math.min(capacity, last_tokens + (delta * refill_rate))

if filled_tokens >= requested then
    local new_tokens = filled_tokens - requested
    redis.call('HSET', key, 'tokens', tostring(new_tokens), 'last_refreshed', tostring(now))
    redis.call('EXPIRE', key, math.ceil(capacity / math.max(refill_rate, 1)) * 2)
    return {1, math.floor(new_tokens)}
else
    redis.call('HSET', key, 'tokens', tostring(filled_tokens), 'last_refreshed', tostring(now))
    redis.call('EXPIRE', key, math.ceil(capacity / math.max(refill_rate, 1)) * 2)
    return {0, math.floor(filled_tokens)}
end
"""


# Salt prefix constants for API key HMAC and PBKDF2 key derivation
API_KEY_SALT_PREFIX = b"pulseengine_api_key_salt:"
API_KEY_HMAC_PREFIX = "hmac_sha256"
CLIENT_SECRET_SALT_PREFIX = b"pulseengine_client_secret_salt:"
PBKDF2_ITERATIONS = 10_000
CLIENT_SECRET_VERSION_PREFIX = "pbkdf2_sha256"


def _legacy_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _dedup_credential_secrets() -> list[str]:
    """Deduplicate active, rotated, and legacy SECRET_KEY values preserving order."""
    return list(
        dict.fromkeys(
            [
                settings.CREDENTIAL_HASH_SECRET,
                *settings.CREDENTIAL_HASH_PREVIOUS_SECRETS,
                settings.SECRET_KEY,
            ]
        )
    )


def _hmac_api_key(api_key: str, secret: str) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        API_KEY_SALT_PREFIX + api_key.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{API_KEY_HMAC_PREFIX}${digest}"


def _pbkdf2_hex(value: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS) -> str:
    return hashlib.pbkdf2_hmac(
        "sha256",
        value.encode("utf-8"),
        salt,
        iterations=iterations,
    ).hex()


def hash_api_key(api_key: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """
    Hash high-entropy random API keys using versioned keyed HMAC-SHA256:
    `hmac_sha256$<64-hex>` (independent of JWT SECRET_KEY).
    If an explicit salt is supplied, preserves PBKDF2-HMAC-SHA256 derivation for that salt.
    """
    if salt is not None:
        return _pbkdf2_hex(api_key, salt, iterations=iterations)
    return _hmac_api_key(api_key, settings.CREDENTIAL_HASH_SECRET)


def api_key_hmac_lookup_hashes(api_key: str) -> list[str]:
    """Fast O(1) keyed HMAC-SHA256 lookup candidates across current and rotated secrets."""
    secrets_list = list(
        dict.fromkeys([settings.CREDENTIAL_HASH_SECRET, *settings.CREDENTIAL_HASH_PREVIOUS_SECRETS])
    )
    return list(dict.fromkeys(_hmac_api_key(api_key, secret) for secret in secrets_list))


def api_key_legacy_lookup_hashes(api_key: str) -> list[str]:
    """
    Legacy PBKDF2 (deduplicated secrets) + bare SHA-256 lookup candidates.
    Offload off the event loop via asyncio.to_thread.
    """
    candidates = [
        _pbkdf2_hex(api_key, API_KEY_SALT_PREFIX + secret.encode("utf-8"))
        for secret in _dedup_credential_secrets()
    ]
    candidates.append(_legacy_sha256(api_key))
    return list(dict.fromkeys(candidates))


def api_key_lookup_hashes(api_key: str) -> list[str]:
    """
    Return candidate lookup hashes for an API key across current HMAC-SHA256,
    rotated HMAC secrets, and (when enabled) legacy PBKDF2/SHA-256 formats.
    """
    candidates = api_key_hmac_lookup_hashes(api_key)
    if settings.ALLOW_LEGACY_API_KEY_HASHES:
        candidates.extend(api_key_legacy_lookup_hashes(api_key))
    return list(dict.fromkeys(candidates))


def verify_api_key(plain_api_key: str, hashed_api_key: str, salt: bytes | None = None) -> bool:
    """Verify raw API key against stored hash using constant-time comparison."""
    if salt is not None:
        computed_hash = hash_api_key(plain_api_key, salt=salt)
        return secrets.compare_digest(computed_hash, hashed_api_key)
    matched = False
    for candidate in api_key_lookup_hashes(plain_api_key):
        if secrets.compare_digest(candidate, hashed_api_key):
            matched = True
    return matched


def hash_client_secret(client_secret: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """
    Hash OAuth client secret using versioned PBKDF2-HMAC-SHA256 with a per-credential random salt.
    Format: pbkdf2_sha256$<iterations>$<salt_hex>$<digest_hex> (independent of SECRET_KEY).
    If an explicit salt is supplied, returns the raw hex digest for that salt.
    """
    if salt is not None:
        return _pbkdf2_hex(client_secret, salt, iterations=iterations)
    random_salt = secrets.token_bytes(16)
    digest_hex = _pbkdf2_hex(client_secret, random_salt, iterations=iterations)
    return f"{CLIENT_SECRET_VERSION_PREFIX}${iterations}${random_salt.hex()}${digest_hex}"


def verify_client_secret(plain_client_secret: str, hashed_client_secret: str, salt: bytes | None = None) -> bool:
    """Verify raw client secret against versioned PBKDF2, legacy PBKDF2, or legacy SHA-256 hashes."""
    if hashed_client_secret.startswith(f"{CLIENT_SECRET_VERSION_PREFIX}$"):
        parts = hashed_client_secret.split("$")
        if len(parts) != 4:
            return False
        try:
            iterations = int(parts[1])
            stored_salt = bytes.fromhex(parts[2])
            expected_hex = parts[3]
        except ValueError:
            return False
        computed_hex = _pbkdf2_hex(plain_client_secret, stored_salt, iterations=iterations)
        return secrets.compare_digest(computed_hex, expected_hex)

    if salt is not None:
        computed_hash = _pbkdf2_hex(plain_client_secret, salt)
        return secrets.compare_digest(computed_hash, hashed_client_secret)

    candidates = [
        _pbkdf2_hex(plain_client_secret, CLIENT_SECRET_SALT_PREFIX + settings.CREDENTIAL_HASH_SECRET.encode("utf-8")),
        *[
            _pbkdf2_hex(plain_client_secret, CLIENT_SECRET_SALT_PREFIX + prev.encode("utf-8"))
            for prev in settings.CREDENTIAL_HASH_PREVIOUS_SECRETS
        ],
        _pbkdf2_hex(plain_client_secret, CLIENT_SECRET_SALT_PREFIX + settings.SECRET_KEY.encode("utf-8")),
        _legacy_sha256(plain_client_secret),
    ]
    matched = False
    for candidate in candidates:
        if secrets.compare_digest(candidate, hashed_client_secret):
            matched = True
    return matched


def create_access_token(data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
    """Create short-lived JWT access token."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(UTC) + expires_delta
    else:
        expire = datetime.now(UTC) + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire, "type": "access"})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt


def create_refresh_token(data: dict[str, Any], expires_delta: timedelta | None = None) -> str:
    """Create longer-lived JWT refresh token."""
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(UTC) + expires_delta
    else:
        expire = datetime.now(UTC) + timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    to_encode.update({"exp": expire, "type": "refresh"})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return encoded_jwt


def decode_token(token: str) -> dict[str, Any]:
    """Decode and validate internal HS256 JWT token."""
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])


_jwks_clients: dict[str, PyJWKClient] = {}


def _get_clerk_jwks_client(jwks_url: str) -> PyJWKClient:
    """Return a cached PyJWKClient instance keyed by JWKS URL (5-minute JWKS TTL)."""
    client = _jwks_clients.get(jwks_url)
    if client is None:
        client = PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=300)
        _jwks_clients[jwks_url] = client
    return client


async def decode_clerk_token(token: str) -> dict[str, Any]:
    """
    Decode and validate a Clerk RS256 session JWT without blocking the event loop.

    Fail-closed requirements:
    - CLERK_ISSUER must be set.
    - Either CLERK_JWT_KEY (PEM public key, zero-I/O) or CLERK_JWKS_URL must be set.
    - Strictly RS256, requires exp/nbf/sub/iss, 5s leeway.
    - Authorized Party (azp) claim must match an origin in settings.CORS_ORIGINS.
    """
    issuer = (settings.CLERK_ISSUER or "").strip()
    jwt_key = (settings.CLERK_JWT_KEY or "").strip()
    jwks_url = (settings.CLERK_JWKS_URL or "").strip()

    if not issuer or (not jwt_key and not jwks_url):
        raise ValueError("Clerk authentication is not configured.")

    if jwt_key:
        signing_key: Any = jwt_key.replace("\\n", "\n")
    else:
        jwks_client = _get_clerk_jwks_client(jwks_url)
        jwk = await asyncio.to_thread(jwks_client.get_signing_key_from_jwt, token)
        signing_key = jwk.key

    audience = (settings.CLERK_AUDIENCE or "").strip() or None
    decode_kwargs: dict[str, Any] = {
        "algorithms": ["RS256"],
        "issuer": issuer,
        "leeway": 5,
        "options": {
            "require": ["exp", "nbf", "sub", "iss"],
            "verify_aud": audience is not None,
        },
    }
    if audience is not None:
        decode_kwargs["audience"] = audience

    payload: dict[str, Any] = jwt.decode(token, signing_key, **decode_kwargs)

    azp = payload.get("azp")
    allowed_origins = {origin.rstrip("/") for origin in settings.CORS_ORIGINS if origin}
    if not isinstance(azp, str) or azp.rstrip("/") not in allowed_origins:
        raise ValueError("Invalid or missing authorized party (azp) claim.")

    return payload


async def check_rate_limit(
    redis: Redis,
    identifier: str,
    capacity: int | None = None,
    refill_rate: float | None = None,
    requested: int = 1,
) -> tuple[bool, int]:
    """
    Check and consume tokens using Redis Token Bucket.
    Returns (is_allowed, remaining_tokens).
    """
    cap = capacity or settings.RATE_LIMIT_REQUESTS
    rate = refill_rate or (settings.RATE_LIMIT_REQUESTS / settings.RATE_LIMIT_WINDOW_SECONDS)
    now = time.time()
    key = f"ratelimit:{identifier}"

    result = await redis.eval(
        LUA_TOKEN_BUCKET,
        1,
        key,
        cap,
        rate,
        now,
        requested,
    )
    allowed = bool(result[0] == 1)
    remaining = int(result[1])
    return allowed, remaining
