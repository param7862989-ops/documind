import json
from typing import Annotated, List, Union
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Fragments of the sample SECRET_KEY values in this public repository. Anyone can read those keys.
PUBLISHED_KEY_MARKERS = (
    "default", "change_in_production", "replace_with", "local_development", "supersecret", "ci_test",
)


class Settings(BaseSettings):
    PROJECT_NAME: str = "DocuMind API"
    VERSION: str = "1.0.0"
    API_V1_STR: str = "/api/v1"
    ENVIRONMENT: str = "development"
    
    # CORS: comma-separated or a JSON list. NoDecode hands the raw text to the validator below.
    BACKEND_CORS_ORIGINS: Annotated[List[str], NoDecode] = [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
        "http://127.0.0.1:8000"
    ]

    @field_validator("BACKEND_CORS_ORIGINS", mode="before")
    def assemble_cors_origins(cls, v: Union[str, List[str]]) -> List[str]:
        if isinstance(v, str):
            return json.loads(v) if v.lstrip().startswith("[") else [i.strip() for i in v.split(",") if i.strip()]
        return v

    RATE_LIMITING_ENABLED: bool = True
    # Proxies between the internet and this app that append to X-Forwarded-For. 0 = reachable directly.
    TRUSTED_PROXY_COUNT: int = 1

    # Security & JWT
    SECRET_KEY: str = "documind_default_super_secret_jwt_key_change_in_production_987654321"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24  # 24 hours

    # Database
    DATABASE_URL: str = "postgresql://postgres:postgres@localhost:5432/documind"

    # AI Provider Selection ("gemini", "openai", "fallback", "mock")
    AI_PROVIDER: str = "gemini"
    AI_TIMEOUT_SECONDS: int = 60  # per attempt

    # Google Gemini Configuration
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-2"

    # OpenAI Configuration (Retained for backward compatibility)
    OPENAI_API_KEY: str = ""
    OPENAI_MODEL: str = "gpt-4o-mini"

    # Embeddings Configuration ("gemini", "openai", "local", "mock")
    EMBEDDING_PROVIDER: str = "gemini"
    EMBEDDING_MODEL: str = "gemini-embedding-2"
    EMBEDDING_DIMENSION: int = 1536

    # RAG Search & Ranking Parameters
    RAG_TOP_K: int = 6
    RAG_SIMILARITY_THRESHOLD: float = 0.20
    RAG_ENABLE_HYBRID: bool = True
    RAG_ENABLE_RERANKING: bool = True
    AI_QUOTA_PER_USER_DAILY: int = 200
    LOG_LEVEL: str = "INFO"

    # Cloud Object Storage ("local", "supabase", "s3", "r2")
    STORAGE_PROVIDER: str = "local"  # "local", "supabase", or "s3"
    LOCAL_STORAGE_DIR: str = "./storage/uploads"
    MAX_FILE_SIZE_MB: int = 50
    S3_BUCKET_NAME: str = "documind-documents"
    S3_REGION: str = "us-east-1"
    S3_ACCESS_KEY: str = ""
    S3_SECRET_KEY: str = ""
    S3_ENDPOINT_URL: str = ""  # For MinIO or Cloudflare R2

    # Supabase Storage Configuration (Free Tier Persistent Storage)
    SUPABASE_URL: str = ""
    SUPABASE_SERVICE_ROLE_KEY: str = ""
    SUPABASE_STORAGE_BUCKET: str = "documind-documents"

    @field_validator("ENVIRONMENT")
    def normalize_environment(cls, v: str) -> str:
        return v.strip().lower()

    @model_validator(mode="after")
    def validate_production(self) -> "Settings":
        """Refuses to start in production with secrets that are missing or published in this repository."""
        if self.ENVIRONMENT != "production":
            return self

        if len(self.SECRET_KEY) < 32 or any(m in self.SECRET_KEY.lower() for m in PUBLISHED_KEY_MARKERS):
            raise ValueError(
                "CRITICAL SECURITY: In production ENVIRONMENT, SECRET_KEY must be set to a secure, random string at least 32 characters long."
            )
        providers = {self.AI_PROVIDER.lower(), self.EMBEDDING_PROVIDER.lower()}
        for provider, key in (("gemini", "GEMINI_API_KEY"), ("openai", "OPENAI_API_KEY")):
            if provider in providers and not getattr(self, key):
                raise ValueError(
                    f"CRITICAL: {key} must be configured in production when AI_PROVIDER or EMBEDDING_PROVIDER is '{provider}'."
                )
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,  # startup errors must not print secrets into the logs
    )


settings = Settings()
