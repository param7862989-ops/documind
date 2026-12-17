"""Chat behaviour across document deletion, changed selections and several turns."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.core.database import engine
from app.main import app
from app.services.rag import rag_service

client = TestClient(app)
API = "/api/v1"


@pytest.fixture
def headers():
    res = client.post(f"{API}/auth/register", json={"email": f"{uuid.uuid4().hex}@example.com", "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def upload(headers, name, text):
    return client.post(f"{API}/documents/upload", headers=headers, files={"file": (name, text.encode(), "text/plain")}).json()["id"]


def ask(headers, content, **body):
    return client.post(f"{API}/chat", headers=headers, json={"content": content, **body})


def cited(response):
    return {c["document_title"] for c in response.json()["citations"]}


@pytest.fixture
def docs(headers):
    return (
        upload(headers, "payments.txt", "Payment terms: invoices are due within thirty days of receipt."),
        upload(headers, "zebras.txt", "Zebra care: zebras must be fed at noon each day by the keeper."),
    )


def test_old_chat_keeps_working_after_one_of_its_documents_is_deleted(headers, docs):
    payments, zebras = docs
    conversation = ask(headers, "When are invoices due?", document_ids=[payments, zebras]).json()["conversation_id"]
    assert client.delete(f"{API}/documents/{zebras}", headers=headers).status_code == 204

    reopened = client.get(f"{API}/chat/conversations/{conversation}", headers=headers).json()
    assert reopened["selected_document_ids"] == [payments]
    res = ask(headers, "When are invoices due?", conversation_id=conversation, document_ids=reopened["selected_document_ids"])
    assert res.status_code == 200


def test_clearing_the_selection_searches_every_document(headers, docs):
    payments, _ = docs
    conversation = ask(headers, "When are invoices due?", document_ids=[payments]).json()["conversation_id"]
    assert "zebras" in cited(ask(headers, "When are zebras fed?", conversation_id=conversation, document_ids=[]))


def test_chat_remembers_the_latest_selection(headers, docs):
    payments, zebras = docs
    conversation = ask(headers, "When are invoices due?", document_ids=[payments]).json()["conversation_id"]
    ask(headers, "When are zebras fed?", conversation_id=conversation, document_ids=[zebras])
    reopened = client.get(f"{API}/chat/conversations/{conversation}", headers=headers).json()
    assert reopened["selected_document_ids"] == [zebras]
    # Leaving the field out means "same documents as before".
    assert cited(ask(headers, "When are zebras fed?", conversation_id=conversation)) == {"zebras"}


def test_conversations_are_listed_by_latest_activity(headers, docs):
    first = ask(headers, "When are invoices due?").json()["conversation_id"]
    second = ask(headers, "When are zebras fed?").json()["conversation_id"]
    ask(headers, "When are invoices due?", conversation_id=first)
    listed = [c["id"] for c in client.get(f"{API}/chat/conversations", headers=headers).json()]
    assert listed == [first, second]


class FakeLLM:
    """Stands in for the AI provider and records what it was asked."""

    def __init__(self, error=None):
        self.calls, self.error, self.open_connections = [], error, []

    def get_model_name(self):
        return "fake-model"

    def generate_answer(self, **kwargs):
        self.calls.append(kwargs)
        self.open_connections.append(engine.pool.checkedout())
        if self.error:
            raise self.error
        return {"answer": f"Answer {len(self.calls)}", "token_count": 7, "latency_ms": 1.0, "model": "fake-model"}


@pytest.fixture
def llm(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr("app.services.llm.get_llm_provider", lambda: fake)
    return fake


def test_no_database_connection_is_held_while_the_ai_works(headers, docs, llm, monkeypatch):
    real_embed, during_embedding = rag_service.embedding_service.get_query_embedding, []

    def embed(query):
        during_embedding.append(engine.pool.checkedout())
        return real_embed(query)

    monkeypatch.setattr(rag_service.embedding_service, "get_query_embedding", embed)
    ask(headers, "When are invoices due?")
    client.post(f"{API}/chat/compare", headers=headers, json={"document_ids": list(docs), "query": "invoices zebras"})
    assert during_embedding == [0, 0]
    assert llm.open_connections == [0, 0]


def test_failed_answer_leaves_nothing_behind(headers, docs, llm):
    conversation = ask(headers, "When are invoices due?").json()["conversation_id"]
    llm.error = RuntimeError("provider is down, key=secret")

    for body in ({}, {"conversation_id": conversation}):
        res = ask(headers, "When are invoices due?", **body)
        assert res.status_code == 502
        assert "secret" not in res.text

    listed = client.get(f"{API}/chat/conversations", headers=headers).json()
    assert [c["id"] for c in listed] == [conversation]
    messages = client.get(f"{API}/chat/conversations/{conversation}", headers=headers).json()["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]


def test_question_is_sent_to_the_ai_once(headers, docs, llm):
    conversation = ask(headers, "When are invoices due?").json()["conversation_id"]
    ask(headers, "When are zebras fed?", conversation_id=conversation)
    assert llm.calls[0]["conversation_history"] == []
    assert [m["content"] for m in llm.calls[1]["conversation_history"]] == ["When are invoices due?", "Answer 1"]


def test_comparison_embeds_the_question_once(headers, docs, monkeypatch):
    real_embed, calls = rag_service.embedding_service.get_query_embedding, []
    monkeypatch.setattr(rag_service.embedding_service, "get_query_embedding", lambda q: calls.append(q) or real_embed(q))
    res = client.post(f"{API}/chat/compare", headers=headers, json={"document_ids": list(docs), "query": "invoices zebras"})
    assert res.status_code == 200
    assert len(calls) == 1
