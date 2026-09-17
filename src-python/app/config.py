"""
Application configuration loaded from environment variables.
Credentials and model settings are configurable - never hardcoded.
"""

from urllib.parse import urlparse

from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from .env file or environment variables."""

    # Server
    host: str = "127.0.0.1"
    port: int = 8741
    debug: bool = False
    app_environment: str = "development"
    persistence_backend: str = "sqlite"
    cors_allowed_origins: str = "http://127.0.0.1:1420,http://localhost:1420,tauri://localhost,http://tauri.localhost"

    # Production identity and persistence. These are defined now so deployment
    # configuration has stable names; the legacy SQLite adapter remains active
    # until the tenant-scoped DynamoDB repositories are implemented.
    supabase_jwt_issuer: str = ""
    supabase_jwks_url: str = ""
    supabase_jwt_audience: str = "authenticated"
    supabase_jwks_cache_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    supabase_jwks_fetch_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    supabase_jwt_leeway_seconds: int = Field(default=30, ge=0, le=120)
    dynamodb_table_name: str = "vighnai-development"
    dynamodb_region: str = "ap-south-1"
    dynamodb_billing_mode: str = "PROVISIONED"
    dynamodb_read_capacity: int = 5
    dynamodb_write_capacity: int = 5
    dynamodb_endpoint_url: str = ""

    # Sarvam AI
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai"

    # Resume OCR provider strategy:
    #   "sarvam"    → Sarvam OCR first (hosted, high accuracy); Tesseract only as
    #                 a backup if Sarvam is unavailable. This is the default so
    #                 resumes are read by Sarvam AI rather than local OCR.
    #   "auto"      → Tesseract first (free); fall back to Sarvam OCR only when
    #                 the local result is thin/low-quality (cheapest + accurate)
    #   "tesseract" → local Tesseract only (fully free/offline, no Sarvam cost)
    resume_ocr_provider: str = "sarvam"
    # Minimum characters from Tesseract before we consider it "good enough"
    # (below this in auto mode, we try Sarvam as a fallback).
    resume_ocr_min_chars: int = 120

    # Deepgram TTS (Aura). Low-cost natural voice for AI speech, with browser
    # TTS as an automatic fallback if the key/quota is unavailable.
    deepgram_api_key: str = ""
    deepgram_base_url: str = "https://api.deepgram.com"
    deepgram_tts_model: str = "aura-asteria-en"
    # Deepgram Speech-to-Text is used only as a noise-robust fallback for
    # English when Sarvam returns an empty/garbled transcript, so Deepgram
    # credits are spent only on the hard turns that actually need it.
    deepgram_stt_model: str = "nova-3"

    # AWS Bedrock
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    # Managed runtimes reserve AWS_REGION and set it to the deployment region,
    # which is not necessarily where the model is available. This dedicated
    # setting keeps model routing explicit and independent of that.
    bedrock_region: str = ""
    bedrock_model_id: str = "zai.glm-4.7-flash"
    bedrock_api_key: str = ""  # Bedrock API Key (alternative to IAM credentials)

    # Mulaqat audio ingress. The route reads at most one byte beyond this cap
    # before rejecting, so unsupported clients cannot force an unbounded read.
    interview_max_audio_bytes: int = Field(
        default=25 * 1024 * 1024,
        gt=0,
        le=100 * 1024 * 1024,
    )

    # Tark uses the same bounded, server-side audio ingestion model as Mulaqat.
    tark_max_audio_bytes: int = Field(
        default=25 * 1024 * 1024,
        gt=0,
        le=100 * 1024 * 1024,
    )

    # Server-only Azure Speech pronunciation assessment. Sarvam remains the
    # canonical transcript provider; Azure text is retained only as evidence.
    azure_speech_key: str = ""
    azure_speech_region: str = "eastus"
    azure_speech_endpoint: str = ""
    azure_speech_locale: str = "en-US"
    azure_speech_timeout_seconds: float = Field(default=45.0, gt=0, le=180)
    fundamentals_max_audio_bytes: int = Field(
        default=25 * 1024 * 1024,
        gt=0,
        le=100 * 1024 * 1024,
    )
    fundamentals_max_audio_seconds: float = Field(default=180.0, gt=0, le=600)

    # Honsla stage-performance rehearsal. All audio is transcribed by Sarvam;
    # English report/script text uses Bedrock while configured Indian languages
    # use Sarvam Chat. The comma-separated IDs are validated by honsla_language.
    honsla_max_audio_bytes: int = Field(
        default=25 * 1024 * 1024,
        gt=0,
        le=100 * 1024 * 1024,
    )
    honsla_max_audio_seconds: float = Field(default=600.0, gt=0, le=1800)
    # One UTF-8 byte ceiling is enforced for pasted, uploaded, generated,
    # persisted, and browser-submitted scripts. It intentionally leaves ample
    # room under the repository's 64 KiB serialized STATE limit.
    honsla_max_script_bytes: int = Field(default=16_000, gt=0, le=32_000)
    honsla_max_script_file_bytes: int = Field(default=3 * 1024 * 1024, gt=0, le=20 * 1024 * 1024)
    honsla_retention_days: int = Field(default=90, ge=1, le=3650)
    honsla_sarvam_chat_model: str = "sarvam-105b"
    honsla_sarvam_chat_timeout_seconds: float = Field(default=60.0, gt=0, le=180)
    honsla_enabled_languages: str = "english,hindi,tamil,telugu,bengali,marathi,gujarati,kannada,malayalam,punjabi,urdu"

    # Paths
    db_path: str = "data/english_coach.db"

    @property
    def is_development(self) -> bool:
        """Expose interactive API documentation only in local development."""
        return self.app_environment.strip().lower() in {"development", "local", "test"}

    def validate_auth_configuration(self) -> None:
        """Fail startup outside development when Supabase verification is unsafe."""
        issuer = self.supabase_jwt_issuer.rstrip("/")
        jwks_url = self.supabase_jwks_url.strip()
        if not issuer or not jwks_url or not self.supabase_jwt_audience.strip():
            raise ValueError("Supabase JWT issuer, JWKS URL, and audience are required.")
        issuer_url = urlparse(issuer)
        jwks = urlparse(jwks_url)
        if issuer_url.scheme != "https" or not issuer_url.netloc:
            raise ValueError("SUPABASE_JWT_ISSUER must be an HTTPS URL.")
        if jwks.scheme != "https" or not jwks.netloc:
            raise ValueError("SUPABASE_JWKS_URL must be an HTTPS URL.")
        if jwks_url != f"{issuer}/.well-known/jwks.json":
            raise ValueError("SUPABASE_JWKS_URL must be the issuer's well-known JWKS endpoint.")

    def validate_persistence_configuration(self) -> None:
        """Require explicit DynamoDB persistence outside local development."""
        backend = self.persistence_backend.strip().lower()
        if backend not in {"sqlite", "dynamodb"}:
            raise ValueError("PERSISTENCE_BACKEND must be either sqlite or dynamodb.")
        if not self.is_development and backend != "dynamodb":
            raise ValueError("Production requires PERSISTENCE_BACKEND=dynamodb.")
        if backend == "dynamodb":
            if not self.dynamodb_table_name.strip() or not self.dynamodb_region.strip():
                raise ValueError("DynamoDB table name and region are required.")
            endpoint = self.dynamodb_endpoint_url.strip()
            if endpoint and not self.is_development:
                raise ValueError("A custom DynamoDB endpoint is forbidden outside development.")

    @property
    def cors_origins(self) -> list[str]:
        """Return unique explicit browser origins allowed to call the API."""
        origins = list(dict.fromkeys(
            origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()
        ))
        if "*" in origins:
            raise ValueError("Wildcard CORS origins are forbidden when credentials are enabled.")
        return origins

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()
