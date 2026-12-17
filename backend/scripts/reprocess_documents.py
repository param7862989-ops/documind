"""
Reads every stored document again and rebuilds its chunks and embeddings.

Run it once after an upgrade that changes text extraction, chunking or the embedding model.
It calls the configured embedding provider for every document.

Usage (from backend/): python scripts/reprocess_documents.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.models  # noqa: E402,F401  registers the tables
from app.core.database import SessionLocal  # noqa: E402
from app.models.document import Document  # noqa: E402
from app.services.ingestion import ingestion_pipeline  # noqa: E402


def main():
    with SessionLocal() as db:
        document_ids = [row[0] for row in db.query(Document.id).order_by(Document.created_at)]

    for number, document_id in enumerate(document_ids, 1):
        ingestion_pipeline.process_document(document_id)
        with SessionLocal() as db:
            document = db.get(Document, document_id)
            if document:
                print(f"[{number}/{len(document_ids)}] {document_id} {document.status.value} {document.error_message or ''}")


if __name__ == "__main__":
    main()
