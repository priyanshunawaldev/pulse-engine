import time

import httpx
import pytest

from app.core.security import check_rate_limit
from tests.conftest import TEST_CLIENT_ID, TEST_CLIENT_SECRET


@pytest.mark.asyncio
async def test_unauthenticated_request_fails(client: httpx.AsyncClient):
    resp = await client.get("/v1/accounts")
    assert resp.status_code == 401
    assert "Missing or invalid authentication" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_invalid_api_key_fails(client: httpx.AsyncClient):
    resp = await client.get("/v1/accounts", headers={"X-API-Key": "completely_fake_invalid_key"})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_oauth_jwt_flow_and_bearer_access(client: httpx.AsyncClient):
    # 1. Exchange client credentials for tokens
    token_resp = await client.post(
        "/v1/auth/token",
        json={"client_id": TEST_CLIENT_ID, "client_secret": TEST_CLIENT_SECRET},
    )
    assert token_resp.status_code == 200
    token_data = token_resp.json()
    assert "access_token" in token_data
    assert "refresh_token" in token_data
    access_token = token_data["access_token"]
    refresh_token = token_data["refresh_token"]

    # 2. Use JWT Bearer token to access protected endpoint
    jwt_headers = {"Authorization": f"Bearer {access_token}"}
    acc_resp = await client.get("/v1/accounts", headers=jwt_headers)
    assert acc_resp.status_code == 200

    # 3. Refresh token
    refresh_resp = await client.post(
        "/v1/auth/refresh",
        json={"refresh_token": refresh_token},
    )
    assert refresh_resp.status_code == 200
    new_data = refresh_resp.json()
    assert "access_token" in new_data
    assert new_data["access_token"] != access_token


@pytest.mark.asyncio
async def test_redis_token_bucket_rate_limiter(test_redis):
    # Test token bucket with capacity 3, refill rate 0.1 tokens/sec
    identifier = "test_limiter_client"

    # Consume 3 tokens
    allow1, rem1 = await check_rate_limit(test_redis, identifier, capacity=3, refill_rate=0.1, requested=1)
    allow2, rem2 = await check_rate_limit(test_redis, identifier, capacity=3, refill_rate=0.1, requested=1)
    allow3, rem3 = await check_rate_limit(test_redis, identifier, capacity=3, refill_rate=0.1, requested=1)

    assert allow1 is True and rem1 == 2
    assert allow2 is True and rem2 == 1
    assert allow3 is True and rem3 == 0

    # 4th request must be rejected
    allow4, rem4 = await check_rate_limit(test_redis, identifier, capacity=3, refill_rate=0.1, requested=1)
    assert allow4 is False
    assert rem4 == 0


@pytest.mark.asyncio
async def test_create_api_key_and_client_endpoints(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
):
    # 0. Anonymous creation must be rejected
    assert (await client.post("/v1/auth/api-keys", json={"name": "Anon Key"})).status_code == 401
    assert (await client.post("/v1/auth/clients", json={"name": "Anon Client"})).status_code == 401

    # 1. Create API Key with admin credentials
    key_resp = await client.post(
        "/v1/auth/api-keys",
        json={"name": "Integration Test Key"},
        headers=admin_headers,
    )
    assert key_resp.status_code == 201
    key_data = key_resp.json()
    assert key_data["api_key"].startswith("pk_live_")
    raw_key = key_data["api_key"]

    # 2. Verify new API Key can access protected endpoint
    acc_resp = await client.get("/v1/accounts", headers={"X-API-Key": raw_key})
    assert acc_resp.status_code == 200

    # 3. Register OAuth Client with admin credentials
    client_resp = await client.post(
        "/v1/auth/clients",
        json={"name": "Automated Testing Suite Client"},
        headers=admin_headers,
    )
    assert client_resp.status_code == 201
    c_data = client_resp.json()
    assert c_data["client_id"].startswith("client_")
    assert c_data["client_secret"].startswith("sec_")

    # 4. Exchange new client credentials for token
    token_resp = await client.post(
        "/v1/auth/token",
        json={"client_id": c_data["client_id"], "client_secret": c_data["client_secret"]},
    )
    assert token_resp.status_code == 200
    assert "access_token" in token_resp.json()


@pytest.mark.asyncio
async def test_invalid_jwt_bearer_token(client: httpx.AsyncClient):
    resp = await client.get("/v1/accounts", headers={"Authorization": "Bearer invalid.token.payload"})
    assert resp.status_code == 401
    assert "Invalid or expired authentication credentials" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_api_rate_limit_exceeded_429(
    client: httpx.AsyncClient,
    admin_headers: dict[str, str],
    test_redis,
    monkeypatch,
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "RATE_LIMIT_REQUESTS", 1)
    monkeypatch.setattr(settings, "RATE_LIMIT_WINDOW_SECONDS", 60)

    key_resp = await client.post(
        "/v1/auth/api-keys",
        json={"name": "Rate Limited Key"},
        headers=admin_headers,
    )
    api_key = key_resp.json()["api_key"]
    headers = {"X-API-Key": api_key}

    r1 = await client.get("/v1/accounts", headers=headers)
    assert r1.status_code == 200

    r2 = await client.get("/v1/accounts", headers=headers)
    assert r2.status_code == 429
    assert "Rate limit exceeded" in r2.json()["detail"]


def test_pbkdf2_cryptographic_key_and_secret_derivation(monkeypatch):
    import hashlib

    from app.core.config import settings
    from app.core.security import (
        hash_api_key,
        hash_client_secret,
        verify_api_key,
        verify_client_secret,
    )

    test_key = "pk_live_sec_test_random_entropy_key_12345"
    test_secret = "sec_test_oauth_client_secret_67890"

    # API Key hashing & verification (versioned HMAC-SHA256; bare unsalted SHA-256 rejected)
    key_hash = hash_api_key(test_key)
    assert key_hash.startswith("hmac_sha256$")
    assert len(key_hash) == len("hmac_sha256$") + 64
    assert len(key_hash) <= 128
    assert verify_api_key(test_key, key_hash) is True
    assert verify_api_key("pk_live_wrong_key", key_hash) is False
    bare_sha256_key_hash = hashlib.sha256(test_key.encode("utf-8")).hexdigest()
    assert verify_api_key(test_key, bare_sha256_key_hash) is False

    # Client Secret hashing & verification (versioned format with per-credential salt)
    secret_hash = hash_client_secret(test_secret)
    assert secret_hash.startswith("pbkdf2_sha256$")
    assert verify_client_secret(test_secret, secret_hash) is True
    assert verify_client_secret("sec_wrong_secret", secret_hash) is False
    bare_sha256_secret_hash = hashlib.sha256(test_secret.encode("utf-8")).hexdigest()
    assert verify_client_secret(test_secret, bare_sha256_secret_hash) is False

    # Rotating SECRET_KEY does not invalidate API keys or client secrets
    monkeypatch.setattr(settings, "SECRET_KEY", "rotated_jwt_secret_key_for_test_0123456789")
    assert verify_api_key(test_key, key_hash) is True
    assert verify_client_secret(test_secret, secret_hash) is True

    # Rotating CREDENTIAL_HASH_SECRET via CREDENTIAL_HASH_PREVIOUS_SECRETS keeps old HMAC keys valid
    old_secret = settings.CREDENTIAL_HASH_SECRET
    monkeypatch.setattr(settings, "CREDENTIAL_HASH_SECRET", "new_credential_hash_secret_for_test_99999")
    monkeypatch.setattr(settings, "CREDENTIAL_HASH_PREVIOUS_SECRETS", [old_secret])
    assert verify_api_key(test_key, key_hash) is True

    # Custom salt verification retains explicit-salt PBKDF2 derivation
    custom_salt = b"test_dedicated_salt_bytes_12345"
    custom_hash = hash_api_key(test_key, salt=custom_salt)
    assert custom_hash != key_hash
    assert verify_api_key(test_key, custom_hash, salt=custom_salt) is True
    assert verify_api_key(test_key, custom_hash) is False


def test_legacy_pbkdf2_secret_deduplication(monkeypatch):
    from app.core import security
    from app.core.config import settings

    calls: list[bytes] = []
    orig_pbkdf2 = security._pbkdf2_hex

    def spy_pbkdf2(value: str, salt: bytes, iterations: int = security.PBKDF2_ITERATIONS) -> str:
        calls.append(salt)
        return orig_pbkdf2(value, salt, iterations=iterations)

    monkeypatch.setattr(security, "_pbkdf2_hex", spy_pbkdf2)
    monkeypatch.setattr(settings, "CREDENTIAL_HASH_SECRET", "dup_secret_value")
    monkeypatch.setattr(settings, "CREDENTIAL_HASH_PREVIOUS_SECRETS", ["dup_secret_value", "other_secret"])
    monkeypatch.setattr(settings, "SECRET_KEY", "dup_secret_value")

    hashes = security.api_key_legacy_lookup_hashes("pk_live_dedup_check")
    # 2 unique secrets -> 2 PBKDF2 calls -> 2 hashes
    assert len(calls) == 2
    assert len(hashes) == 2


@pytest.mark.asyncio
async def test_api_key_fast_path_legacy_flag_and_max_length(
    client: httpx.AsyncClient,
    test_db,
    monkeypatch,
):
    from app.api import deps
    from app.core import security
    from app.core.config import settings
    from app.models.auth import APIKeyRecord
    from tests.conftest import TEST_API_KEY

    # 1. Oversized key (>256 chars) is rejected immediately before any hashing or DB lookup
    def fail_if_called(*args, **kwargs):
        raise AssertionError("Hashing must not run for oversized X-API-Key")

    with monkeypatch.context() as m:
        m.setattr(deps, "api_key_hmac_lookup_hashes", fail_if_called)
        m.setattr(deps, "api_key_legacy_lookup_hashes", fail_if_called)
        m.setattr(security, "_hmac_api_key", fail_if_called)
        oversized = await client.get("/v1/accounts", headers={"X-API-Key": "k" * 257})
        assert oversized.status_code == 401

    # 2. Fast-path HMAC API key auth never invokes legacy PBKDF2 fallback
    def fail_legacy(*args, **kwargs):
        raise AssertionError("Legacy PBKDF2 fallback must not run on HMAC cache hit")

    with monkeypatch.context() as m:
        m.setattr(deps, "api_key_legacy_lookup_hashes", fail_legacy)
        fast_resp = await client.get("/v1/accounts", headers={"X-API-Key": TEST_API_KEY})
        assert fast_resp.status_code == 200

    # 3. Legacy PBKDF2-hashed key succeeds when ALLOW_LEGACY_API_KEY_HASHES=True, fails when False
    legacy_raw_key = "pk_live_legacy_pbkdf2_only_key_9876543210"
    legacy_pbkdf2_hash = security._pbkdf2_hex(
        legacy_raw_key,
        security.API_KEY_SALT_PREFIX + settings.CREDENTIAL_HASH_SECRET.encode("utf-8"),
    )
    test_db.add(APIKeyRecord(key_hash=legacy_pbkdf2_hash, name="Legacy PBKDF2 Key", is_active=True))
    await test_db.commit()

    monkeypatch.setattr(settings, "ALLOW_LEGACY_API_KEY_HASHES", True)
    allowed_resp = await client.get("/v1/accounts", headers={"X-API-Key": legacy_raw_key})
    assert allowed_resp.status_code == 200

    monkeypatch.setattr(settings, "ALLOW_LEGACY_API_KEY_HASHES", False)
    denied_resp = await client.get("/v1/accounts", headers={"X-API-Key": legacy_raw_key})
    assert denied_resp.status_code == 401


@pytest.mark.asyncio
async def test_oauth_token_invalid_client_credentials(client: httpx.AsyncClient):
    # 1. Invalid secret for existing client
    resp1 = await client.post(
        "/v1/auth/token",
        json={"client_id": TEST_CLIENT_ID, "client_secret": "completely_wrong_secret"},
    )
    assert resp1.status_code == 401
    assert "Invalid client credentials" in resp1.json()["detail"]

    # 2. Non-existent client (exercises timing side-channel mitigation)
    resp2 = await client.post(
        "/v1/auth/token",
        json={"client_id": "client_nonexistent_id", "client_secret": "any_secret"},
    )
    assert resp2.status_code == 401
    assert "Invalid client credentials" in resp2.json()["detail"]


def _generate_rsa_keypair() -> tuple[str, str]:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv_pem, pub_pem


def _sign_clerk_jwt(
    private_pem: str,
    *,
    sub: str = "user_clerk_alice",
    iss: str = "https://clerk.example.test",
    azp: str | None = "http://localhost:5173",
    exp_offset: int = 300,
    nbf_offset: int = -10,
    extra_claims: dict | None = None,
) -> str:
    import jwt

    now = int(time.time())
    payload: dict = {
        "sub": sub,
        "iss": iss,
        "exp": now + exp_offset,
        "nbf": now + nbf_offset,
        "iat": now,
    }
    if azp is not None:
        payload["azp"] = azp
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, private_pem, algorithm="RS256", headers={"kid": "test-kid-1"})


@pytest.mark.asyncio
async def test_clerk_rs256_pem_and_jwks_verification(
    client: httpx.AsyncClient,
    monkeypatch,
):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from app.core.config import settings
    from app.core.security import _jwks_clients

    priv_pem, pub_pem = _generate_rsa_keypair()
    issuer = "https://clerk.example.test"

    monkeypatch.setattr(settings, "CLERK_ISSUER", issuer)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", pub_pem)
    monkeypatch.setattr(settings, "CLERK_JWKS_URL", None)
    monkeypatch.setattr(settings, "CLERK_AUDIENCE", None)

    # 1. Valid Clerk RS256 token via local PEM key (zero network I/O)
    alice_token = _sign_clerk_jwt(priv_pem, sub="user_alice", iss=issuer, azp="http://localhost:5173")
    alice_headers = {"Authorization": f"Bearer {alice_token}"}
    resp = await client.get("/v1/accounts", headers=alice_headers)
    assert resp.status_code == 200

    # 2. Admin provisioning endpoints must reject Clerk RS256 tokens
    assert (await client.post("/v1/auth/api-keys", json={"name": "Nope"}, headers=alice_headers)).status_code == 401
    assert (await client.post("/v1/auth/clients", json={"name": "Nope"}, headers=alice_headers)).status_code == 401

    # 3. Valid Clerk RS256 token via mocked PyJWKClient (run via asyncio.to_thread)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", None)
    monkeypatch.setattr(settings, "CLERK_JWKS_URL", "https://clerk.example.test/.well-known/jwks.json")
    _jwks_clients.clear()

    fake_jwks = MagicMock()
    fake_jwks.get_signing_key_from_jwt.return_value = SimpleNamespace(key=pub_pem)
    with patch("app.core.security.PyJWKClient", return_value=fake_jwks) as mock_cls:
        r_jwks = await client.get("/v1/accounts", headers=alice_headers)
        assert r_jwks.status_code == 200
        mock_cls.assert_called_once_with(
            "https://clerk.example.test/.well-known/jwks.json",
            cache_jwk_set=True,
            lifespan=300,
        )
        fake_jwks.get_signing_key_from_jwt.assert_called_once_with(alice_token)


@pytest.mark.asyncio
async def test_clerk_rs256_fail_closed_validation(
    client: httpx.AsyncClient,
    monkeypatch,
):
    import jwt

    from app.core.config import settings

    priv_pem, pub_pem = _generate_rsa_keypair()
    issuer = "https://clerk.example.test"

    monkeypatch.setattr(settings, "CLERK_ISSUER", issuer)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", pub_pem)
    monkeypatch.setattr(settings, "CLERK_JWKS_URL", None)

    # Expired token
    expired = _sign_clerk_jwt(priv_pem, iss=issuer, exp_offset=-60)
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {expired}"})).status_code == 401

    # Wrong issuer
    wrong_iss = _sign_clerk_jwt(priv_pem, iss="https://evil.example.test")
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {wrong_iss}"})).status_code == 401

    # Missing azp
    no_azp = _sign_clerk_jwt(priv_pem, iss=issuer, azp=None)
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {no_azp}"})).status_code == 401

    # Mismatched azp
    bad_azp = _sign_clerk_jwt(priv_pem, iss=issuer, azp="https://evil.attacker.com")
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {bad_azp}"})).status_code == 401

    # Disallowed alg=none and alg=HS384
    import base64
    import json

    def _b64(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    none_tok = f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64({'sub': 'x', 'iss': issuer, 'exp': int(time.time()) + 60, 'nbf': int(time.time()) - 5, 'azp': 'http://localhost:5173'})}."
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {none_tok}"})).status_code == 401

    hs384_tok = jwt.encode(
        {"sub": "x", "iss": issuer, "exp": int(time.time()) + 60, "nbf": int(time.time()) - 5, "type": "access"},
        settings.SECRET_KEY,
        algorithm="HS384",
    )
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {hs384_tok}"})).status_code == 401

    # Unconfigured Clerk settings fail closed
    valid_tok = _sign_clerk_jwt(priv_pem, iss=issuer)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", None)
    monkeypatch.setattr(settings, "CLERK_JWKS_URL", None)
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {valid_tok}"})).status_code == 401

    monkeypatch.setattr(settings, "CLERK_JWT_KEY", pub_pem)
    monkeypatch.setattr(settings, "CLERK_ISSUER", None)
    assert (await client.get("/v1/accounts", headers={"Authorization": f"Bearer {valid_tok}"})).status_code == 401


@pytest.mark.asyncio
async def test_clerk_cross_tenant_isolation(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch,
):
    from app.core.config import settings

    priv_pem, pub_pem = _generate_rsa_keypair()
    issuer = "https://clerk.example.test"
    monkeypatch.setattr(settings, "CLERK_ISSUER", issuer)
    monkeypatch.setattr(settings, "CLERK_JWT_KEY", pub_pem)
    monkeypatch.setattr(settings, "CLERK_JWKS_URL", None)

    alice_headers = {"Authorization": f"Bearer {_sign_clerk_jwt(priv_pem, sub='user_alice', iss=issuer)}"}
    bob_headers = {"Authorization": f"Bearer {_sign_clerk_jwt(priv_pem, sub='user_bob', iss=issuer)}"}

    # Unscoped system account created via X-API-Key
    sys_acc = (
        await client.post(
            "/v1/accounts",
            json={"owner_name": "System Vault", "currency": "USD", "initial_balance": "1000.0000"},
            headers=auth_headers,
        )
    ).json()

    # Alice creates two accounts, transfers between them, registers a webhook
    a1 = (
        await client.post(
            "/v1/accounts",
            json={"owner_name": "Alice Checking", "currency": "USD", "initial_balance": "500.0000"},
            headers=alice_headers,
        )
    ).json()
    a2 = (
        await client.post(
            "/v1/accounts",
            json={"owner_name": "Alice Savings", "currency": "USD", "initial_balance": "0.0000"},
            headers=alice_headers,
        )
    ).json()
    tx_alice_resp = await client.post(
        "/v1/transactions",
        json={
            "idempotency_key": "alice_tx_001",
            "description": "Alice transfer",
            "entries": [
                {"account_id": a1["id"], "amount": "-50.0000", "entry_type": "DEBIT"},
                {"account_id": a2["id"], "amount": "50.0000", "entry_type": "CREDIT"},
            ],
        },
        headers=alice_headers,
    )
    assert tx_alice_resp.status_code == 200
    tx_alice = tx_alice_resp.json()

    sub_alice_resp = await client.post(
        "/v1/webhooks",
        json={
            "account_id": a1["id"],
            "target_url": "https://webhook.example/alice",
            "event_types": ["transaction.completed"],
        },
        headers=alice_headers,
    )
    assert sub_alice_resp.status_code == 201
    sub_alice = sub_alice_resp.json()

    # Bob creates his own account
    b1 = (
        await client.post(
            "/v1/accounts",
            json={"owner_name": "Bob Checking", "currency": "USD", "initial_balance": "200.0000"},
            headers=bob_headers,
        )
    ).json()

    # Bob's lists only show Bob's resources
    bob_accs = (await client.get("/v1/accounts", headers=bob_headers)).json()["items"]
    assert [a["id"] for a in bob_accs] == [b1["id"]]
    assert (await client.get("/v1/transactions", headers=bob_headers)).json()["items"] == []
    assert (await client.get("/v1/webhooks", headers=bob_headers)).json()["items"] == []

    # Bob gets 404 (never 403) on every Alice and system resource
    assert (await client.get(f"/v1/accounts/{a1['id']}", headers=bob_headers)).status_code == 404
    assert (await client.get(f"/v1/accounts/{sys_acc['id']}", headers=bob_headers)).status_code == 404
    assert (await client.get(f"/v1/accounts/{a1['id']}/ledger", headers=bob_headers)).status_code == 404
    assert (await client.patch(f"/v1/accounts/{a1['id']}/close", headers=bob_headers)).status_code == 404
    assert (
        await client.post(
            "/v1/transactions",
            json={
                "idempotency_key": "bob_steal_001",
                "entries": [
                    {"account_id": a1["id"], "amount": "-10.0000", "entry_type": "DEBIT"},
                    {"account_id": b1["id"], "amount": "10.0000", "entry_type": "CREDIT"},
                ],
            },
            headers=bob_headers,
        )
    ).status_code == 404
    # Bob also cannot probe Alice's idempotency_key
    assert (
        await client.post(
            "/v1/transactions",
            json={
                "idempotency_key": "alice_tx_001",
                "description": "Alice transfer",
                "entries": [
                    {"account_id": a1["id"], "amount": "-50.0000", "entry_type": "DEBIT"},
                    {"account_id": a2["id"], "amount": "50.0000", "entry_type": "CREDIT"},
                ],
            },
            headers=bob_headers,
        )
    ).status_code == 404
    assert (await client.get(f"/v1/transactions/{tx_alice['id']}", headers=bob_headers)).status_code == 404
    assert (await client.post(f"/v1/transactions/{tx_alice['id']}/reverse", headers=bob_headers)).status_code == 404
    assert (
        await client.post(
            "/v1/webhooks",
            json={"account_id": a1["id"], "target_url": "https://webhook.example/bob"},
            headers=bob_headers,
        )
    ).status_code == 404
    assert (await client.delete(f"/v1/webhooks/{sub_alice['id']}", headers=bob_headers)).status_code == 404
    assert (await client.get(f"/v1/webhooks/{sub_alice['id']}/deliveries", headers=bob_headers)).status_code == 404

    # Alice still sees her own resources and can reverse her own transaction
    assert (await client.get(f"/v1/accounts/{a1['id']}", headers=alice_headers)).status_code == 200
    assert (await client.get(f"/v1/accounts/{a1['id']}/ledger", headers=alice_headers)).status_code == 200
    assert (await client.get(f"/v1/transactions/{tx_alice['id']}", headers=alice_headers)).status_code == 200
    assert (await client.get(f"/v1/webhooks/{sub_alice['id']}/deliveries", headers=alice_headers)).status_code == 200
    assert len((await client.get("/v1/transactions", headers=alice_headers)).json()["items"]) == 1
    assert (await client.get(f"/v1/accounts/{sys_acc['id']}", headers=alice_headers)).status_code == 404

    # Unscoped API key retains full visibility
    api_accs = {a["id"] for a in (await client.get("/v1/accounts", headers=auth_headers)).json()["items"]}
    assert {sys_acc["id"], a1["id"], a2["id"], b1["id"]}.issubset(api_accs)


@pytest.mark.asyncio
async def test_auth_token_rate_limiting_and_malformed_cursors(
    client: httpx.AsyncClient,
    auth_headers: dict[str, str],
    monkeypatch,
):
    from app.core.config import settings

    # 1. Malformed pagination cursors must return 400 Bad Request, never 500
    for bad_cursor in ["!!!not-base64!!!", "bm90LWEtdXVpZA=="]:
        assert (await client.get(f"/v1/accounts?cursor={bad_cursor}", headers=auth_headers)).status_code == 400
        assert (await client.get(f"/v1/transactions?cursor={bad_cursor}", headers=auth_headers)).status_code == 400
        assert (await client.get(f"/v1/webhooks?cursor={bad_cursor}", headers=auth_headers)).status_code == 400

    # 2. Unauthenticated /v1/auth/token resists credential stuffing with 429
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_REQUESTS", 3)
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_WINDOW_SECONDS", 60)
    statuses = [
        (
            await client.post(
                "/v1/auth/token",
                json={"client_id": TEST_CLIENT_ID, "client_secret": f"wrong_{i}"},
            )
        ).status_code
        for i in range(5)
    ]
    assert 401 in statuses
    assert 429 in statuses
