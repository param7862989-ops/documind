"""Background processing must survive restarts, overlaps and deletions."""
import asyncio
import threading
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal, engine
from app.main import app
from app.models.document import Document, DocumentChunk, DocumentStatus
from app.services import storage as storage_module
from app.services.ingestion import IngestionPipeline, ingestion_pipeline
from app.services.storage import LocalStorageService, SupabaseStorageService

client = TestClient(app)
API = "/api/v1"


@pytest.fixture
def headers():
    res = client.post(f"{API}/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def upload(headers, text=b"Payment is due in thirty days."):
    return client.post(f"{API}/documents/upload", headers=headers, files={"file": ("a.txt", text)}).json()["id"]


def set_document(doc_id, **values):
    with SessionLocal() as db:
        db.query(Document).filter(Document.id == doc_id).update(values)
        db.commit()


def status_of(headers, doc_id):
    return client.get(f"{API}/documents/{doc_id}/status", headers=headers).json()


def count_chunks(doc_id):
    with SessionLocal() as db:
        return db.query(DocumentChunk).filter(DocumentChunk.document_id == doc_id).count()


@pytest.mark.parametrize("interrupted", [DocumentStatus.QUEUED, DocumentStatus.PROCESSING])
def test_interrupted_documents_are_finished_after_a_restart(headers, interrupted):
    doc_id = upload(headers)
    set_document(doc_id, status=interrupted)
    with TestClient(app):  # runs the startup code
        pass
    assert status_of(headers, doc_id)["status"] == "READY"


def test_document_that_keeps_crashing_the_server_is_given_up(headers):
    doc_id = upload(headers)
    set_document(doc_id, status=DocumentStatus.PROCESSING, processing_attempts=3)
    with TestClient(app):
        pass
    status = status_of(headers, doc_id)
    assert status["status"] == "FAILED"
    assert "interrupted" in status["error_message"]

    # A manual retry starts again from zero.
    assert client.post(f"{API}/documents/{doc_id}/retry", headers=headers).status_code == 200
    assert status_of(headers, doc_id)["status"] == "READY"


def test_submitted_documents_are_processed_in_the_background(headers):
    doc_id = upload(headers)
    set_document(doc_id, status=DocumentStatus.QUEUED)
    pipeline = IngestionPipeline()
    pipeline.submit(doc_id)
    deadline = time.time() + 10
    while status_of(headers, doc_id)["status"] != "READY" and time.time() < deadline:
        time.sleep(0.02)
    pipeline.stop()
    assert status_of(headers, doc_id)["status"] == "READY"


def test_no_database_connection_is_held_while_embedding(headers, monkeypatch):
    doc_id = upload(headers)
    real, during = ingestion_pipeline.embedding_service.get_embeddings, []
    monkeypatch.setattr(
        ingestion_pipeline.embedding_service, "get_embeddings",
        lambda texts: during.append(engine.pool.checkedout()) or real(texts),
    )
    ingestion_pipeline.process_document(doc_id)
    assert during == [0]


def test_document_deleted_while_processing_stays_deleted(headers, monkeypatch):
    doc_id = upload(headers)
    real = ingestion_pipeline.embedding_service.get_embeddings

    def delete_then_embed(texts):
        assert client.delete(f"{API}/documents/{doc_id}", headers=headers).status_code == 204
        return real(texts)

    monkeypatch.setattr(ingestion_pipeline.embedding_service, "get_embeddings", delete_then_embed)
    ingestion_pipeline.process_document(doc_id)
    assert client.get(f"{API}/documents/{doc_id}", headers=headers).status_code == 404
    assert count_chunks(doc_id) == 0


@pytest.mark.skipif(engine.dialect.name != "postgresql", reason="SQLite has no row locks")
def test_overlapping_runs_do_not_duplicate_or_lose_chunks(headers, monkeypatch):
    doc_id = upload(headers, b"\n\n".join(b"Clause %d. " % i + b"Payment is due in thirty days. " * 20 for i in range(8)))
    expected = count_chunks(doc_id)
    real, barrier = ingestion_pipeline.embedding_service.get_embeddings, threading.Barrier(4)

    def embed_together(texts):
        vectors = real(texts)
        barrier.wait(timeout=10)
        return vectors

    monkeypatch.setattr(ingestion_pipeline.embedding_service, "get_embeddings", embed_together)
    runs = [threading.Thread(target=ingestion_pipeline.process_document, args=(doc_id,)) for _ in range(4)]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert count_chunks(doc_id) == expected
    assert status_of(headers, doc_id) == {**status_of(headers, doc_id), "status": "READY", "chunk_count": expected}


def test_error_shown_to_the_user_has_no_internal_details(headers, monkeypatch):
    doc_id = upload(headers)
    monkeypatch.setattr(
        ingestion_pipeline.embedding_service, "get_embeddings",
        lambda texts: (_ for _ in ()).throw(RuntimeError("https://internal.example key=secret")),
    )
    ingestion_pipeline.process_document(doc_id)
    status = status_of(headers, doc_id)
    assert status["status"] == "FAILED"
    assert "secret" not in status["error_message"]
    assert count_chunks(doc_id) > 0  # the last good version stays searchable after a retry


def test_slow_storage_does_not_block_other_requests(headers, monkeypatch):
    import httpx
    real_save = LocalStorageService.save_file

    def slow_save(self, *args, **kwargs):
        time.sleep(1)
        return real_save(self, *args, **kwargs)

    monkeypatch.setattr(LocalStorageService, "save_file", slow_save)

    async def scenario():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            start = time.perf_counter()
            uploading = asyncio.create_task(http.post(f"{API}/documents/upload", headers=headers, files={"file": ("a.txt", b"Text.")}))
            await asyncio.sleep(0.2)
            assert (await http.get("/health")).status_code == 200
            waited = time.perf_counter() - start
            assert (await uploading).status_code == 202
            return waited

    assert asyncio.run(scenario()) < 0.7


@pytest.mark.parametrize("failure", [lambda self, path: False, lambda self, path: 1 / 0])
def test_document_is_kept_when_its_file_could_not_be_deleted(headers, monkeypatch, failure):
    doc_id = upload(headers)
    with monkeypatch.context() as m:
        m.setattr(LocalStorageService, "delete_file", failure)
        assert client.delete(f"{API}/documents/{doc_id}", headers=headers).status_code == 502
    assert client.get(f"{API}/documents/{doc_id}", headers=headers).status_code == 200
    assert client.delete(f"{API}/documents/{doc_id}", headers=headers).status_code == 204


def test_document_whose_file_is_already_gone_can_be_deleted(headers):
    doc_id = upload(headers)
    path = client.get(f"{API}/documents/{doc_id}", headers=headers).json()["storage_path"]
    assert LocalStorageService().delete_file(path) is True
    assert client.delete(f"{API}/documents/{doc_id}", headers=headers).status_code == 204


def test_local_file_can_be_deleted_after_moving_to_cloud_storage(headers, monkeypatch):
    doc_id = upload(headers)
    for name, value in {"STORAGE_PROVIDER": "supabase", "SUPABASE_URL": "https://x.supabase.co", "SUPABASE_SERVICE_ROLE_KEY": "k"}.items():
        monkeypatch.setattr(storage_module.settings, name, value)
    assert client.delete(f"{API}/documents/{doc_id}", headers=headers).status_code == 204


@pytest.mark.parametrize("status, body, deleted", [
    (200, "{}", True),
    (404, "", True),
    (400, '{"statusCode":"404","error":"not_found","message":"Object not found"}', True),
    (400, '{"statusCode":"403","error":"Unauthorized"}', False),
    (500, "", False),
])
def test_supabase_reports_whether_the_file_is_gone(monkeypatch, status, body, deleted):
    import httpx
    monkeypatch.setattr(storage_module.settings, "SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setattr(storage_module.settings, "SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setattr(httpx.Client, "delete", lambda self, url, **kw: httpx.Response(status, text=body))
    assert SupabaseStorageService().delete_file("supabase://documind-documents/uploads/u/d/original.pdf") is deleted
