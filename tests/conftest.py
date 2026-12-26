import os
import subprocess
import sys
from collections.abc import AsyncGenerator

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool, StaticPool

TEST_API_KEY = "pk_test_live_secret_key_pulseengine_123456"
TEST_CLIENT_ID = "client_test_id"
TEST_CLIENT_SECRET = "client_test_secret"
TEST_ADMIN_KEY = "adm_test_pulseengine_secret_key_0123456789abcdef"

USE_SQLITE_TESTS = os.getenv("USE_SQLITE_TESTS") == "1"


def _resolve_postgres_test_url() -> str:
    raw_url = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not raw_url:
        raise RuntimeError(
            "DATABASE_URL (or TEST_DATABASE_URL) must be set to a PostgreSQL URL "
            "ending in '_test' (or set USE_SQLITE_TESTS=1 explicitly)."
        )
    if not raw_url.startswith(("postgresql://", "postgresql+asyncpg://")):
        raise RuntimeError(
            f"Refusing non-PostgreSQL DATABASE_URL '{raw_url}'. "
            "Tests require real PostgreSQL unless USE_SQLITE_TESTS=1 is explicitly set."
        )
    parsed = make_url(raw_url)
    db_name = parsed.database or ""
    if not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run destructive test fixtures against database '{db_name}'. "
            "Target database name MUST end with '_test'."
        )
    if raw_url.startswith("postgresql://"):
        raw_url = raw_url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return raw_url


def _resolve_redis_test_url() -> str:
    test_url = os.getenv("TEST_REDIS_URL")
    if test_url:
        return test_url
    raw_url = os.getenv("REDIS_URL")
    if not raw_url:
        raise RuntimeError(
            "TEST_REDIS_URL (or REDIS_URL with ALLOW_DESTRUCTIVE_REDIS_FLUSH=1) must be set "
            "(or set USE_SQLITE_TESTS=1 explicitly)."
        )
    if os.getenv("ALLOW_DESTRUCTIVE_REDIS_FLUSH") != "1":
        raise RuntimeError(
            "Refusing to run FLUSHDB against REDIS_URL without explicit TEST_REDIS_URL "
            "or ALLOW_DESTRUCTIVE_REDIS_FLUSH=1."
        )
    return raw_url


@pytest.fixture(scope="session", autouse=True)
def configure_test_environment():
    """Configure Celery in-memory broker, admin key, and run Alembic migrations on real Postgres."""
    from app.core.config import settings
    from app.workers.celery_app import celery_app

    celery_app.conf.update(
        broker_url="memory://",
        result_backend="cache+memory://",
        task_ignore_result=True,
    )

    # Set test admin key even before Settings formally declares ADMIN_API_KEY (Red Phase compatibility)
    settings.__dict__["ADMIN_API_KEY"] = TEST_ADMIN_KEY
    os.environ["ADMIN_API_KEY"] = TEST_ADMIN_KEY

    if not USE_SQLITE_TESTS:
        db_url = _resolve_postgres_test_url()
        redis_url = _resolve_redis_test_url()
        settings.DATABASE_URL = db_url
        settings.REDIS_URL = redis_url

        env = os.environ.copy()
        env["DATABASE_URL"] = db_url
        env["REDIS_URL"] = redis_url
        env["ADMIN_API_KEY"] = TEST_ADMIN_KEY
        # Run migrations in a subprocess to avoid asyncio.run() inside an active event loop
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            check=True,
        )


@pytest.fixture
async def test_redis():
    """Provide an isolated real Redis client (or FakeRedis only when USE_SQLITE_TESTS=1)."""
    import app.core.redis as redis_core

    if USE_SQLITE_TESTS:
        import fakeredis.aioredis

        redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    else:
        from redis.asyncio import from_url

        redis = from_url(
            _resolve_redis_test_url(),
            encoding="utf-8",
            decode_responses=True,
        )
        await redis.ping()

    prev_client = redis_core._redis_client
    redis_core._redis_client = redis
    try:
        await redis.flushdb()
        yield redis
    finally:
        try:
            await redis.flushdb()
        finally:
            redis_core._redis_client = prev_client
            await redis.aclose()


async def _truncate_postgres_tables(engine) -> None:
    """Safely truncate all public tables (except alembic_version) after verifying *_test DB."""
    async with engine.begin() as conn:
        current_db = (await conn.execute(text("SELECT current_database()"))).scalar_one()
        if not str(current_db).endswith("_test"):
            raise RuntimeError(
                f"ABORTED TRUNCATE: connected database '{current_db}' does not end with '_test'."
            )
        rows = (
            await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version' "
                    "ORDER BY tablename"
                )
            )
        ).scalars().all()
        if rows:
            quoted = ", ".join(f'"{name}"' for name in rows)
            await conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def test_engine():
    """Per-test async engine on real PostgreSQL (NullPool) or explicit SQLite fallback."""
    from app.models.base import Base

    if USE_SQLITE_TESTS:
        engine = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()
    else:
        db_url = _resolve_postgres_test_url()
        engine = create_async_engine(db_url, poolclass=NullPool)
        await _truncate_postgres_tables(engine)
        try:
            yield engine
        finally:
            await _truncate_postgres_tables(engine)
            await engine.dispose()


@pytest.fixture
async def test_session_factory(test_engine):
    return async_sessionmaker(
        bind=test_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


@pytest.fixture
async def test_db(test_session_factory) -> AsyncGenerator[AsyncSession]:
    from app.core.security import hash_api_key, hash_client_secret
    from app.models.auth import APIKeyRecord, ClientRecord

    async with test_session_factory() as session:
        key_hash = hash_api_key(TEST_API_KEY)
        api_key_rec = APIKeyRecord(
            key_hash=key_hash,
            name="Automated Test Suite API Key",
            is_active=True,
        )
        session.add(api_key_rec)

        secret_hash = hash_client_secret(TEST_CLIENT_SECRET)
        client_rec = ClientRecord(
            client_id=TEST_CLIENT_ID,
            client_secret_hash=secret_hash,
            name="Automated Test OAuth Client",
            is_active=True,
        )
        session.add(client_rec)
        await session.commit()

        yield session


@pytest.fixture
async def client(
    test_session_factory,
    test_redis,
    test_db,
) -> AsyncGenerator[httpx.AsyncClient]:
    """Async HTTP client pre-configured with FastAPI dependency overrides."""
    from app.api.deps import get_db, get_redis_dep
    from app.main import app

    async def _override_get_db() -> AsyncGenerator[AsyncSession]:
        async with test_session_factory() as session:
            yield session

    async def _override_get_redis():
        yield test_redis

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_redis_dep] = _override_get_redis

    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac

    app.dependency_overrides.clear()


@pytest.fixture
def auth_headers() -> dict[str, str]:
    return {"X-API-Key": TEST_API_KEY}


@pytest.fixture
def admin_headers() -> dict[str, str]:
    return {"X-Admin-Key": TEST_ADMIN_KEY}
