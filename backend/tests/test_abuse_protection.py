"""One caller must not be able to freeze, fill or brute-force the service."""
import asyncio
import time
import uuid

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.config import settings
from app.core.rate_limiter import InMemoryRateLimiter
from app.main import app
from app.services.text_cleaner import clean_text

client = TestClient(app)
UPLOAD = "/api/v1/documents/upload"
MB = 1024 * 1024


def new_user():
    res = client.post("/api/v1/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def post_stream(path, headers, total_mb):
    """Sends a body of unknown length straight to the app. Returns (status, MB the app read)."""
    read = 0
    status = None
    start = b'--B\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'

    async def receive():
        nonlocal read
        if read >= total_mb:
            return {"type": "http.request", "body": b"\r\n--B--\r\n", "more_body": False}
        read += 1
        return {"type": "http.request", "body": (start if read == 1 else b"") + b"a" * MB, "more_body": True}

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "client": ("203.0.113.9", 1), "server": ("test", 80),
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    asyncio.run(app(scope, receive, send))
    return status, read


def test_one_long_word_does_not_freeze_text_cleaning():
    start = time.perf_counter()
    clean_text("a" * 300_000)
    assert time.perf_counter() - start < 1


def test_upload_without_login_is_rejected_before_the_body_is_read():
    status, read = post_stream(UPLOAD, {"Content-Type": "multipart/form-data; boundary=B"}, total_mb=20)
    assert status == 401
    assert read == 0


def test_oversized_upload_is_cut_off_while_it_streams(monkeypatch):
    monkeypatch.setattr(settings, "MAX_FILE_SIZE_MB", 2)
    status, read = post_stream(UPLOAD, {**new_user(), "Content-Type": "multipart/form-data; boundary=B"}, total_mb=50)
    assert status == 413
    assert read <= 4


def test_json_bodies_are_limited_to_one_megabyte():
    res = client.post("/api/v1/auth/login", json={"email": "a@example.com", "password": "x" * (2 * MB)})
    assert res.status_code == 413


def test_upload_without_a_file_is_a_validation_error():
    assert client.post(UPLOAD, headers=new_user(), files={"other": ("a.txt", b"x")}).status_code == 422


def request_from(forwarded, peer="10.0.0.1"):
    return Request({"type": "http", "client": (peer, 1), "headers": [(b"x-forwarded-for", forwarded.encode())]})


def count_blocked(requests, **kwargs):
    limiter, blocked = InMemoryRateLimiter(), 0
    for request in requests:
        try:
            limiter.check(request, action_name="login", max_requests=20, **kwargs)
        except HTTPException as exc:
            assert exc.status_code == 429
            blocked += 1
    return blocked


def test_faking_the_forwarded_address_does_not_bypass_the_limit():
    # The proxy appends the real address last; everything before it was typed by the caller.
    assert count_blocked(request_from(f"10.9.8.{i}, 198.51.100.7") for i in range(60)) == 40


def test_real_clients_behind_the_proxy_get_separate_limits():
    assert count_blocked(request_from(f"198.51.100.{i}") for i in range(60)) == 0


def test_forwarded_address_is_ignored_without_a_trusted_proxy(monkeypatch):
    monkeypatch.setattr(settings, "TRUSTED_PROXY_COUNT", 0, raising=False)
    assert count_blocked(request_from(f"198.51.100.{i}") for i in range(60)) == 40


def test_signed_in_users_are_limited_by_account_not_address():
    assert count_blocked((request_from(f"198.51.100.{i}") for i in range(60)), user_id="u1") == 40
