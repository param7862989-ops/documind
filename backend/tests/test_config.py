"""Startup configuration: documented settings must work, unsafe ones must stop the app."""
import os

import pytest

from app.config import Settings, settings
from app.services.storage import get_storage_service

RANDOM_KEY = "9f2c4e61b7a84d0e8c35f1a6d2b9470e5c1f8a3d6b2e4907"
PROD = {"ENVIRONMENT": "production", "SECRET_KEY": RANDOM_KEY, "STORAGE_PROVIDER": "local"}


def load(**values):
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize("raw, expected", [
    ("http://localhost:3000,http://127.0.0.1:3000", ["http://localhost:3000", "http://127.0.0.1:3000"]),
    ("https://documind.vercel.app", ["https://documind.vercel.app"]),
    ('["https://a.example", "https://b.example"]', ["https://a.example", "https://b.example"]),
])
def test_cors_origins_accept_every_documented_format(monkeypatch, raw, expected):
    monkeypatch.setenv("BACKEND_CORS_ORIGINS", raw)
    assert load().BACKEND_CORS_ORIGINS == expected


def test_openai_only_production_starts_without_gemini_key():
    s = load(**PROD, AI_PROVIDER="openai", EMBEDDING_PROVIDER="openai", OPENAI_API_KEY="sk-test")
    assert s.AI_PROVIDER == "openai"


def test_openai_embeddings_in_production_require_openai_key():
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        load(**PROD, AI_PROVIDER="gemini", GEMINI_API_KEY="g-test", EMBEDDING_PROVIDER="openai", OPENAI_API_KEY="")


@pytest.mark.parametrize("published_key", [
    "documind_default_super_secret_jwt_key_change_in_production_987654321",
    "documind_local_development_jwt_secret_key_987654321",
    "replace_with_a_secure_random_production_secret_key_32_chars_min",
    "supersecretjwtkeyforlocaldocumentintelligence",
    "ci_test_jwt_secret_key_32_characters_long_random",
])
def test_production_rejects_secret_keys_published_in_this_repo(published_key):
    with pytest.raises(ValueError, match="CRITICAL SECURITY"):
        load(**{**PROD, "SECRET_KEY": published_key}, GEMINI_API_KEY="g-test")


def test_production_checks_apply_whatever_the_letter_case():
    with pytest.raises(ValueError, match="CRITICAL SECURITY"):
        load(**{**PROD, "ENVIRONMENT": "Production", "SECRET_KEY": "short"}, GEMINI_API_KEY="g-test")


@pytest.mark.parametrize("provider", ["supabase", "s3", "r2", "supabse"])
def test_unconfigured_storage_stops_the_app_instead_of_using_local_disk(monkeypatch, provider):
    monkeypatch.setattr(settings, "STORAGE_PROVIDER", provider)
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "S3_ACCESS_KEY", "S3_SECRET_KEY"):
        monkeypatch.setattr(settings, name, "")
    with pytest.raises(ValueError):
        get_storage_service()


def test_migrations_accept_a_percent_encoded_password(monkeypatch, tmp_path):
    from alembic import command
    from alembic.config import Config

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/p%40ss.db")
    command.upgrade(Config(os.path.join(os.path.dirname(__file__), "..", "alembic.ini")), "head")
    assert list(tmp_path.glob("*.db"))


def test_startup_errors_do_not_print_secrets():
    with pytest.raises(ValueError) as error:
        load(**{**PROD, "SECRET_KEY": "short"}, GEMINI_API_KEY="g-test")
    assert "input_value" not in str(error.value)
