"""The daily AI quota must hold across restarts and parallel requests."""
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.config import settings
from app.core.database import SessionLocal, engine
from app.main import app
from app.services.ai_usage import AIUsageService

client = TestClient(app)
API = "/api/v1"


@pytest.fixture
def user():
    res = client.post(f"{API}/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"}).json()
    return res["user"]["id"], {"Authorization": f"Bearer {res['access_token']}"}


def reserve(user_id, limit):
    """Reserves through a new service object, as after a restart. Returns False when refused."""
    with SessionLocal() as db:
        try:
            AIUsageService().reserve(db, user_id, "chat_message", limit)
            return True
        except HTTPException as exc:
            assert exc.status_code == 429
            return False


def test_quota_survives_a_restart(user):
    assert [reserve(user[0], 2) for _ in range(3)] == [True, True, False]


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="SQLite has no row locks")
def test_parallel_requests_cannot_exceed_the_quota(user):
    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(lambda _: reserve(user[0], 5), range(16))) == 5


def test_uploads_and_questions_share_the_quota(user, monkeypatch):
    _, headers = user
    monkeypatch.setattr(settings, "AI_QUOTA_PER_USER_DAILY", 2)

    def upload():
        return client.post(f"{API}/documents/upload", headers=headers, files={"file": ("a.txt", b"Payment is due.")})

    first = upload()
    assert first.status_code == 202
    assert client.post(f"{API}/chat", headers=headers, json={"content": "When is payment due?"}).status_code == 200
    assert upload().status_code == 429
    assert client.post(f"{API}/documents/{first.json()['id']}/retry", headers=headers).status_code == 429
    assert client.post(f"{API}/chat", headers=headers, json={"content": "When?"}).status_code == 429
    assert len(client.get(f"{API}/documents", headers=headers).json()) == 1


def test_metrics_count_real_usage(user):
    before = client.get(f"{API}/health/metrics").json()["metrics"]
    with SessionLocal() as db:
        service = AIUsageService()
        usage_id = service.reserve(db, user[0], "chat_message", 5)
        service.record_result(db, usage_id, {"model": "m", "token_count": 120, "latency_ms": 5.0})
    after = client.get(f"{API}/health/metrics").json()["metrics"]
    assert after["total_ai_requests"] == before["total_ai_requests"] + 1
    assert after["total_estimated_tokens"] == before["total_estimated_tokens"] + 120
