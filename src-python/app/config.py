"""
Application configuration loaded from environment variables.
Credentials and model settings are configurable - never hardcoded.
"""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from .env file or environment variables."""

    # Server
    host: str = "127.0.0.1"
    port: int = 8741
    debug: bool = False

    # Sarvam AI
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai"

    # Resume OCR provider strategy:
    #   "auto"      → Tesseract first (free); fall back to Sarvam OCR only when
    #                 the local result is thin/low-quality (cheapest + accurate)
    #   "tesseract" → local Tesseract only (fully free/offline, no Sarvam cost)
    #   "sarvam"    → Sarvam OCR first, Tesseract as backup if Sarvam fails
    resume_ocr_provider: str = "auto"
    # Minimum characters from Tesseract before we consider it "good enough"
    # (below this in auto mode, we try Sarvam as a fallback).
    resume_ocr_min_chars: int = 120

    # Deepgram TTS (Aura). Low-cost natural voice for AI speech, with browser
    # TTS as an automatic fallback if the key/quota is unavailable.
    deepgram_api_key: str = ""
    deepgram_base_url: str = "https://api.deepgram.com"
    deepgram_tts_model: str = "aura-asteria-en"

    # AWS Bedrock
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_region: str = "us-east-1"
    bedrock_model_id: str = "zai.glm-4.7-flash"
    bedrock_api_key: str = ""  # Bedrock API Key (alternative to IAM credentials)

    # Paths
    db_path: str = "data/english_coach.db"

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


settings = Settings()
