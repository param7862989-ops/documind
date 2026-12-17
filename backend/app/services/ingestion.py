import logging
from concurrent.futures import ThreadPoolExecutor

from app.core.database import SessionLocal
from app.models.document import Document, DocumentChunk, DocumentStatus
from app.services.storage import get_storage_service
from app.services.extractor import DocumentExtractor
from app.services.chunker import DocumentChunker
from app.services.embeddings import EmbeddingService

logger = logging.getLogger(__name__)

MAX_PROCESSING_ATTEMPTS = 3


class IngestionPipeline:
    def __init__(self):
        self.storage = get_storage_service()
        self.extractor = DocumentExtractor()
        self.chunker = DocumentChunker()
        self.embedding_service = EmbeddingService()
        # Own threads: text recognition is slow and must not use up the threads that answer requests.
        # shortcut: in-process queue, use a job queue when the API runs on several instances
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ingestion")

    def submit(self, document_id: str):
        """Queues a document for processing in the background."""
        self._executor.submit(self.process_document, document_id)

    def stop(self):
        """Drops queued work. Those documents are still QUEUED and are picked up at the next start."""
        self._executor.shutdown(wait=False, cancel_futures=True)

    def resume_unfinished(self):
        """Queues documents whose processing was cut off by a restart."""
        with SessionLocal() as db:
            unfinished = db.query(Document).filter(
                Document.status.in_([DocumentStatus.QUEUED, DocumentStatus.PROCESSING])
            )
            given_up = unfinished.filter(Document.processing_attempts >= MAX_PROCESSING_ATTEMPTS).update(
                {
                    "status": DocumentStatus.FAILED,
                    "error_message": "Processing was interrupted several times. Please retry.",
                },
                synchronize_session=False,
            )
            db.commit()
            document_ids = [doc.id for doc in unfinished.order_by(Document.created_at)]
        for document_id in document_ids:
            self.submit(document_id)
        if document_ids or given_up:
            logger.info("Resumed %d unfinished documents, gave up on %d.", len(document_ids), given_up)

    def process_document(self, document_id: str):
        """
        Executes idempotent background ingestion:
        1. Sets document status to PROCESSING.
        2. Reads the file from storage, extracts text (with OCR fallback), splits it into chunks
           and computes embeddings, without holding a database connection.
        3. Replaces the previous chunks and marks the document READY in one transaction.
        Any failure marks the document FAILED and keeps the previous chunks.
        """
        problem = "Processing could not start."  # shown to the user, details go to the log
        try:
            with SessionLocal() as db:
                doc = db.get(Document, document_id)
                if not doc:
                    logger.error("Document %s not found for background ingestion.", document_id)
                    return
                doc.status = DocumentStatus.PROCESSING
                doc.processing_attempts += 1
                storage_path, filename, title = doc.storage_path, doc.original_filename, doc.title
                db.commit()

            problem = "The stored file could not be loaded."
            file_bytes = self.storage.get_file(storage_path)

            problem = "The file could not be read. It may be damaged or password protected."
            pages_data, total_pages = self.extractor.extract_text_from_file(file_bytes, filename)
            chunk_dicts = self.chunker.chunk_pages(
                pages_data=pages_data,
                document_id=document_id,
                document_title=title,
            )

            problem = "The AI service could not index this document."
            embeddings = self.embedding_service.get_embeddings([c["text_content"] for c in chunk_dicts])

            problem = "The result could not be saved."
            self._save_result(document_id, total_pages, chunk_dicts, embeddings)

        except Exception as e:
            logger.exception("Document processing failed for %s: %s", document_id, e)
            try:
                with SessionLocal() as db:
                    db.query(Document).filter(Document.id == document_id).update(
                        {"status": DocumentStatus.FAILED, "error_message": f"{problem} Please retry or upload it again."}
                    )
                    db.commit()
            except Exception as update_err:
                logger.error("Failed to update document status to FAILED: %s", update_err)

    def _save_result(self, document_id, total_pages, chunk_dicts, embeddings):
        with SessionLocal() as db:
            # The lock makes overlapping runs replace each other's chunks instead of adding to them.
            doc = db.query(Document).filter(Document.id == document_id).with_for_update().first()
            if not doc:
                logger.info("Document %s was deleted while it was processed.", document_id)
                return

            db.query(DocumentChunk).filter(DocumentChunk.document_id == document_id).delete()
            for c_dict, embedding in zip(chunk_dicts, embeddings, strict=True):
                db.add(DocumentChunk(
                    document_id=document_id,
                    chunk_index=c_dict["chunk_index"],
                    page_number=c_dict["page_number"],
                    section_title=c_dict["section_title"],
                    text_content=c_dict["text_content"],
                    embedding=embedding,
                    chunk_metadata=c_dict["chunk_metadata"],
                ))

            doc.page_count = total_pages
            doc.chunk_count = len(chunk_dicts)
            doc.processing_attempts = 0
            if chunk_dicts:
                doc.status = DocumentStatus.READY
                doc.error_message = None
            else:
                # Say so: a READY document that can never be found looks like a broken search.
                doc.status = DocumentStatus.FAILED
                doc.error_message = "No readable text was found in this document."
            db.commit()
            logger.info("Processed document %s: %s with %d chunks.", document_id, doc.status.value, len(chunk_dicts))


ingestion_pipeline = IngestionPipeline()
