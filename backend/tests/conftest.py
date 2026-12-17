"""
Keeps the test suite away from real data and paid APIs.

These values override backend/.env, so running pytest can never write to the database
or call the AI provider configured there. Set TEST_DATABASE_URL to test against PostgreSQL
(run `alembic upgrade head` on it first); otherwise a throwaway SQLite file is used.
"""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="documind-tests-")
os.environ.update(
    ENVIRONMENT="test",
    SECRET_KEY="unit-test-signing-key-not-used-anywhere-else",
    DATABASE_URL=os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_tmp}/test.db",
    AI_PROVIDER="fallback",
    EMBEDDING_PROVIDER="local",
    GEMINI_API_KEY="",
    OPENAI_API_KEY="",
    STORAGE_PROVIDER="local",
    LOCAL_STORAGE_DIR=os.path.join(_tmp, "uploads"),
)

import app.models  # noqa: E402,F401  registers the tables
from app.core.database import Base, engine  # noqa: E402

if engine.dialect.name == "sqlite":
    Base.metadata.create_all(engine)

# Process uploads right away instead of in background threads, so tests can check the result.
from app.services.ingestion import ingestion_pipeline  # noqa: E402

ingestion_pipeline.submit = ingestion_pipeline.process_document
