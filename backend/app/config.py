from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    whisper_clip_model: str = "small"
    whisper_fallback_model: str = "base"
    whisper_compute_type: str = "int8"
    clip_download_margin_sec: float = Field(default=8.0, ge=5.0, le=10.0)
    job_retention_hours: int = Field(default=72, ge=1)
    data_dir: Path = Path("data")


def get_settings() -> Settings:
    """Return a fresh Settings instance for the current environment."""
    return Settings()
