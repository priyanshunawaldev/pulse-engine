# Contributing to PulseEngine

Welcome! Whether you're a junior engineer looking at this as a reference portfolio, or considering contributing, this guide will help you navigate the codebase.

## 🚀 Quick Start for Contributors

```bash
# Clone
cd pulse-engine

# Set up environment
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows
pip install -r requirements-dev.txt

# Install package in development mode
pip install -e ".[dev]"

# Start services (requires Docker)
docker-compose up -d postgres redis

# Run tests
pytest tests/ --cov=app
```

## 🏗️ Project Structure (For New Contributors)

```
pulse-engine/
├── app/
│   ├── api/            # FastAPI endpoints
│   ├── core/           # Config, security (PBKDF2), database
│   ├── services/       # Ledger, locks, idempotency
│   ├── models/         # SQLAlchemy ORM
│   └── schemas/        # Pydantic request/response models
├── tests/              # 70+ automated tests (96.5% coverage)
├── locustfile.py       # Load testing benchmarks
├── alembic/            # Database migrations
└── ENGINEERING_INCIDENTS_AND_LEARNINGS.md  # Real production bug stories
```

## 🧪 Testing Standards

Every contribution must:
- Pass the full test suite (`pytest tests/ --cov=app --cov-fail-under=90`)
- Include tests for new logic (unit or integration)
- Not break existing invariants (zero-sum balance, no overdraft, deadlock freedom)

## 🔐 Security Considerations

- All secrets must use environment variables (`.env.example` is reference only)
- API keys use PBKDF2-HMAC-SHA256 (not plain SHA-256)
- Webhook URLs require SSRF validation
- Never commit `LOCAL_ENGINEERING_INCIDENTS_FULL.md` (local reference only)

## 📚 For Junior Engineers

This project is designed as a learning reference for:
- Building production-grade distributed ledgers
- Understanding concurrency (deadlocks, idempotency, race conditions)
- Security hardening (SSRF, CORS, cryptographic hashing)
- Real-world incident documentation

**How to learn from it:**
1. Read `ENGINEERING_INCIDENTS_AND_LEARNINGS.md` — these are real bugs I solved
2. Check `tests/test_coverage_boost.py` — shows how to cover edge cases
3. Study `app/core/security.py` — PBKDF2 implementation for credential security
4. Run `pytest` and observe which tests cover which invariants

## 📝 Pull Request Process

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/your-feature`)
3. Make your changes with clear commit messages
4. Run full test suite with coverage
5. Submit PR with:
   - What changed and why
   - Which incident/test pattern it relates to (if applicable)
   - Verification that coverage remains ≥90%

## 💬 Getting Help

- For distributed ledger questions: Check `ENGINEERING_INCIDENTS_AND_LEARNINGS.md`
- For architecture: Read `README.md` System Architecture section
- For security patterns: Study `app/core/security.py`
- For concurrency: Review `app/services/lock_service.py`

---

*Built by Priyanshu Nawal (`pnnawal.1839@gmail.com`) as a junior engineer's flagship portfolio — demonstrating that you can build, break, fix, and document production-grade distributed systems.*
