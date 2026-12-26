# Contributing to PulseEngine

Welcome! Here is how to set up, test, and contribute to PulseEngine.

## Quick Start

```bash
# Set up Python 3.14 environment
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -r requirements-dev.txt

# Start PostgreSQL 16 and Redis 7
docker compose up -d postgres redis

# Ensure a dedicated *_test database exists
docker exec pulseengine-postgres psql -U postgres -d postgres -c "CREATE DATABASE pulseengine_test;"

# Run migrations and test suite (requires Postgres *_test DB + Redis)
export DATABASE_URL=postgresql+asyncpg://postgres:<password>@localhost:5432/pulseengine_test
export TEST_REDIS_URL=redis://localhost:6379/15
export ADMIN_API_KEY=your_test_admin_key_at_least_32_characters_long
.venv/bin/alembic upgrade head
.venv/bin/pytest tests/ -v --cov=app --cov-fail-under=90 --cov-report=term-missing
```

## Project Structure

```text
pulse-engine/
├── app/
│   ├── api/            # FastAPI endpoints & fail-closed X-Admin-Key auth
│   ├── core/           # Config, security (PBKDF2), database, Redis
│   ├── services/       # Atomic ledger, idempotency, fail-open locks, reconciliation
│   ├── models/         # SQLAlchemy ORM models
│   └── workers/        # Transactional webhook outbox, leased worker & Beat relay
├── alembic/            # Schema-only database migrations (0001..0003)
├── docs/               # Verified postmortem article
├── tests/              # 82 tests on real PostgreSQL 16 + Redis 7 (94.22% coverage)
└── locustfile.py       # Load testing (Profiles A: mixed, B: hotspot)
```

## Testing Standards

Every contribution must:
- Pass `ruff check app/ tests/ locustfile.py`
- Pass `alembic upgrade head && alembic downgrade -1 && alembic upgrade head` on real Postgres
- Pass the full test suite against real PostgreSQL 16 + Redis 7 (`--cov-fail-under=90`)
- Never silently fall back to SQLite/`fakeredis` (opt-in only via `USE_SQLITE_TESTS=1`)
- Keep all tests targeting a database name ending in `_test`

## Security Considerations

- Never commit `.env` or secrets.
- `ADMIN_API_KEY` must be at least 32 non-whitespace characters; provisioning endpoints fail closed (`503` when misconfigured, `401` when unauthorized).
- Webhook URLs enforce SSRF blocking by default (`ALLOW_PRIVATE_WEBHOOK_URLS=false`).
- See [docs/what-my-ai-agent-called-complete.md](docs/what-my-ai-agent-called-complete.md) for the honest remediation write-up.

## Pull Request Process

1. Create a feature branch.
2. Make small atomic commits (short 3–5 word commit messages).
3. Run `ruff`, migration round-trip, and `pytest` on real Postgres + Redis.
4. Open a PR summarizing what changed, why, and the verified output.
