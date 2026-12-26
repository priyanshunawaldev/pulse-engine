"""
PulseEngine Locust Load & Stress Testing Suite.

Supports two profiles via LOCUST_PROFILE env var:
- mixed   (Profile A): 100-account shared pool with transfers, reads, idempotent replays, and occasional reversals.
- hotspot (Profile B): Single hot-account contention stress (expected 409/422 tracked separately from 5xx/timeouts).

Auth:
- Prefer PULSEENGINE_API_KEY.
- Otherwise requires PULSEENGINE_ADMIN_KEY (sent via X-Admin-Key) to mint a key via POST /v1/auth/api-keys.
"""

import os
import random
import sys
import threading
import uuid

from locust import HttpUser, between, events, tag, task

_SHARED_LOCK = threading.Lock()
_SHARED_ACCOUNTS: list[str] = []
_SHARED_HOT_ACCOUNT: str | None = None
_SHARED_SINK_ACCOUNT: str | None = None
_SHARED_WEBHOOK_REGISTERED = False
_CONTENTION_COUNTS = {"409": 0, "422": 0, "unexpected": 0}
_CONTENTION_LOCK = threading.Lock()


@events.test_start.add_listener
def on_test_start(environment, **kwargs) -> None:
    with _CONTENTION_LOCK:
        for key in _CONTENTION_COUNTS:
            _CONTENTION_COUNTS[key] = 0

    api_key = os.getenv("PULSEENGINE_API_KEY", "").strip()
    admin_key = os.getenv("PULSEENGINE_ADMIN_KEY", "").strip()
    if not api_key and not admin_key:
        print(
            "ERROR: Set PULSEENGINE_API_KEY or PULSEENGINE_ADMIN_KEY before running Locust.",
            file=sys.stderr,
        )
        environment.process_exit_code = 1
        if environment.runner is not None:
            environment.runner.quit()
        elif getattr(environment.parsed_options, "headless", False):
            sys.exit(1)


def _record_contention(status_code: int) -> None:
    with _CONTENTION_LOCK:
        if status_code == 409:
            _CONTENTION_COUNTS["409"] += 1
        elif status_code == 422:
            _CONTENTION_COUNTS["422"] += 1
        else:
            _CONTENTION_COUNTS["unexpected"] += 1


def _ensure_api_key(client) -> str:
    api_key = os.getenv("PULSEENGINE_API_KEY", "").strip()
    if api_key:
        return api_key

    admin_key = os.getenv("PULSEENGINE_ADMIN_KEY", "").strip()
    if not admin_key:
        raise RuntimeError("Set PULSEENGINE_API_KEY or PULSEENGINE_ADMIN_KEY before running Locust.")

    resp = client.post(
        "/v1/auth/api-keys",
        json={"name": f"Locust-Runner-{uuid.uuid4().hex[:8]}"},
        headers={"Content-Type": "application/json", "X-Admin-Key": admin_key},
        name="/v1/auth/api-keys (Setup)",
    )
    if resp.status_code != 201:
        raise RuntimeError(f"Failed to mint Locust API key: {resp.status_code} {resp.text}")
    return resp.json()["api_key"]


def _ensure_profile_accounts(client, headers: dict[str, str], profile: str) -> None:
    global _SHARED_HOT_ACCOUNT, _SHARED_SINK_ACCOUNT, _SHARED_WEBHOOK_REGISTERED
    with _SHARED_LOCK:
        if profile == "hotspot":
            if _SHARED_HOT_ACCOUNT and _SHARED_SINK_ACCOUNT:
                return
            hot_resp = client.post(
                "/v1/accounts",
                json={
                    "owner_name": "Locust Hot Account",
                    "currency": "USD",
                    "initial_balance": "1000000.0000",
                },
                headers=headers,
                name="/v1/accounts (Hotspot Setup)",
            )
            sink_resp = client.post(
                "/v1/accounts",
                json={
                    "owner_name": "Locust Hot Sink",
                    "currency": "USD",
                    "initial_balance": "1000000.0000",
                },
                headers=headers,
                name="/v1/accounts (Hotspot Setup)",
            )
            if hot_resp.status_code == 201 and sink_resp.status_code == 201:
                _SHARED_HOT_ACCOUNT = hot_resp.json()["id"]
                _SHARED_SINK_ACCOUNT = sink_resp.json()["id"]
        else:
            if len(_SHARED_ACCOUNTS) < 100:
                needed = 100 - len(_SHARED_ACCOUNTS)
                for idx in range(needed):
                    acc_resp = client.post(
                        "/v1/accounts",
                        json={
                            "owner_name": f"Locust Pool #{len(_SHARED_ACCOUNTS) + idx}",
                            "currency": "USD",
                            "initial_balance": "1000000.0000",
                        },
                        headers=headers,
                        name="/v1/accounts (Pool Setup)",
                    )
                    if acc_resp.status_code == 201:
                        _SHARED_ACCOUNTS.append(acc_resp.json()["id"])
            # Register an active webhook subscription on the first pool account to exercise outbox under load
            if _SHARED_ACCOUNTS and not _SHARED_WEBHOOK_REGISTERED:
                wh_resp = client.post(
                    "/v1/webhooks",
                    json={
                        "account_id": _SHARED_ACCOUNTS[0],
                        "target_url": "https://loadtest-receiver.invalid/webhook",
                        "event_types": ["transaction.completed", "transaction.reversed"],
                    },
                    headers=headers,
                    name="/v1/webhooks (Pool Setup)",
                )
                if wh_resp.status_code in (200, 201, 409):
                    _SHARED_WEBHOOK_REGISTERED = True
                else:
                    raise RuntimeError(
                        f"Failed to register Locust webhook subscription: {wh_resp.status_code} {wh_resp.text}"
                    )


class LedgerUser(HttpUser):
    wait_time = between(0.005, 0.02)

    def on_start(self) -> None:
        self.profile = os.getenv("LOCUST_PROFILE", "mixed").strip().lower()
        self.api_key = _ensure_api_key(self.client)
        self.headers = {"Content-Type": "application/json", "X-API-Key": self.api_key}
        _ensure_profile_accounts(self.client, self.headers, self.profile)

        self.last_posted_payload: dict | None = None
        self.last_posted_key: str | None = None
        self.reversible_tx_ids: list[str] = []

    @tag("transfers")
    @task(6)
    def transfer_funds(self) -> None:
        if self.profile == "hotspot":
            if not _SHARED_HOT_ACCOUNT or not _SHARED_SINK_ACCOUNT:
                return
            source, dest = _SHARED_HOT_ACCOUNT, _SHARED_SINK_ACCOUNT
            amount = "1.0000"
        else:
            if len(_SHARED_ACCOUNTS) < 2:
                return
            source, dest = random.sample(_SHARED_ACCOUNTS, 2)
            amount = f"{random.randint(1, 50):.4f}"

        idempotency_key = f"locust_tx_{uuid.uuid4()}"
        payload = {
            "idempotency_key": idempotency_key,
            "description": f"Locust {self.profile} transfer",
            "entries": [
                {"account_id": source, "amount": f"-{amount}", "entry_type": "DEBIT"},
                {"account_id": dest, "amount": amount, "entry_type": "CREDIT"},
            ],
        }

        with self.client.post(
            "/v1/transactions",
            json=payload,
            headers={**self.headers, "Idempotency-Key": idempotency_key},
            name=f"/v1/transactions [Create {self.profile}]",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 201):
                resp.success()
                self.last_posted_payload = payload
                self.last_posted_key = idempotency_key
                if self.profile == "mixed" and len(self.reversible_tx_ids) < 20:
                    self.reversible_tx_ids.append(resp.json()["id"])
            elif resp.status_code in (409, 422):
                _record_contention(resp.status_code)
                # Expected contention/insufficient funds tracked separately from server failures
                resp.success()
            else:
                _record_contention(resp.status_code)
                resp.failure(f"Unexpected transfer status {resp.status_code}: {resp.text[:200]}")

    @tag("reversals")
    @task(1)
    def reverse_occasional_transfer(self) -> None:
        if self.profile != "mixed" or not self.reversible_tx_ids:
            return
        tx_id = self.reversible_tx_ids.pop(0)
        with self.client.post(
            f"/v1/transactions/{tx_id}/reverse",
            headers=self.headers,
            name="/v1/transactions/{id}/reverse",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            elif resp.status_code in (409, 422):
                _record_contention(resp.status_code)
                resp.success()
            else:
                _record_contention(resp.status_code)
                resp.failure(f"Unexpected reversal status {resp.status_code}: {resp.text[:200]}")

    @tag("idempotency")
    @task(1)
    def replay_idempotent_transfer(self) -> None:
        if not self.last_posted_payload or not self.last_posted_key:
            return
        with self.client.post(
            "/v1/transactions",
            json=self.last_posted_payload,
            headers={**self.headers, "Idempotency-Key": self.last_posted_key},
            name="/v1/transactions [Idempotent Replay]",
            catch_response=True,
        ) as resp:
            if resp.status_code in (200, 201):
                resp.success()
            elif resp.status_code == 409:
                _record_contention(409)
                resp.failure(f"Idempotent replay returned 409 Conflict: {resp.text[:200]}")
            else:
                _record_contention(resp.status_code)
                resp.failure(f"Unexpected replay status {resp.status_code}: {resp.text[:200]}")

    @tag("reads")
    @task(3)
    def check_account_balance(self) -> None:
        if self.profile == "hotspot":
            acc_id = _SHARED_HOT_ACCOUNT
        else:
            acc_id = random.choice(_SHARED_ACCOUNTS) if _SHARED_ACCOUNTS else None
        if not acc_id:
            return

        with self.client.get(
            f"/v1/accounts/{acc_id}",
            headers=self.headers,
            name="/v1/accounts/{id} [Get Balance]",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                _record_contention(resp.status_code)
                resp.failure(f"Get account failed: {resp.status_code}")

    @tag("health")
    @task(1)
    def health_check(self) -> None:
        with self.client.get(
            "/health/ready",
            name="/health/ready",
            catch_response=True,
        ) as resp:
            if resp.status_code == 200:
                resp.success()
            else:
                _record_contention(resp.status_code)
                resp.failure(f"Readiness check failed: {resp.status_code}")


@events.test_stop.add_listener
def on_test_stop(environment, **kwargs) -> None:
    total = environment.stats.total
    rps = total.total_rps
    p50 = total.get_response_time_percentile(0.50) or 0.0
    p95 = total.get_response_time_percentile(0.95) or 0.0
    p99 = total.get_response_time_percentile(0.99) or 0.0
    print(
        f"\n[Locust Summary] Profile={os.getenv('LOCUST_PROFILE', 'mixed')} | "
        f"Requests={total.num_requests} | Failures(5xx/timeout/other)={total.num_failures} | "
        f"Expected409={_CONTENTION_COUNTS['409']} | Expected422={_CONTENTION_COUNTS['422']} | "
        f"Unexpected={_CONTENTION_COUNTS['unexpected']} | "
        f"RPS={rps:.2f} | p50={p50:.2f}ms | p95={p95:.2f}ms | p99={p99:.2f}ms"
    )
