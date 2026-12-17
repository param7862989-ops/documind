"""Chat behaviour across document deletion, changed selections and several turns."""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.main import app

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
