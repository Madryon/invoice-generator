"""Application configuration via environment variables and .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Typed application settings loaded from `.env` and environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "Invoice & Bill Maker"
    app_env: str = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # Database
    database_url: str = "sqlite:///./data/invoice_maker.db"

    # Storage paths
    upload_dir: Path = Path("./data/uploads")
    pdf_cache_dir: Path = Path("./data/pdf_cache")
    model_dir: Path = Path("./models")

    # Upload & security limits
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    max_image_pixels: int = Field(default=25_000_000, ge=100_000)
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://127.0.0.1:8000",
            "http://localhost:8000",
            "http://127.0.0.1:3000",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
            "http://localhost:5173",
        ]
    )

    # Rate limiting (in-memory token bucket)
    rate_limit_enabled: bool = True
    rate_limit_capacity: int = Field(default=60, ge=1)
    rate_limit_refill_per_sec: float = Field(default=2.0, gt=0)

    # OCR & concurrency
    ocr_concurrency_limit: int = Field(default=2, ge=1, le=16)
    ocr_queue_timeout_sec: float = Field(default=0.1, ge=0.0, le=30.0)
    ocr_max_image_dim: int = Field(default=1600, ge=256, le=4096)
    ocr_languages: list[str] = Field(default_factory=lambda: ["en"])
    ocr_prefer_onnx: bool = False
    opencv_num_threads: int = Field(default=2, ge=0, le=16)
    enable_scan_warmup: bool = True

    # PDF engine
    pdf_engine: Literal["auto", "weasyprint", "reportlab"] = "auto"

    # Invoice numbering & defaults
    default_invoice_prefix: str = Field(default="INV", min_length=1, max_length=16)
    financial_year_start_month: int = Field(default=4, ge=1, le=12)

    # Background maintenance
    cleanup_max_age_days: int = Field(default=7, ge=1)
    cleanup_interval_seconds: int = Field(default=3600, ge=10)
    optimize_interval_seconds: int = Field(default=21600, ge=60)

    @field_validator("upload_dir", "pdf_cache_dir", "model_dir", mode="before")
    @classmethod
    def _resolve_path(cls, v: str | Path) -> Path:
        p = Path(v)
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
        return p

    @property
    def easyocr_model_dir(self) -> Path:
        return self.model_dir / "easyocr"

    @property
    def easyocr_user_network_dir(self) -> Path:
        return self.easyocr_model_dir / "user_network"

    @property
    def onnx_model_dir(self) -> Path:
        return self.model_dir / "paddleocr"

    @property
    def static_dir(self) -> Path:
        return Path(__file__).resolve().parent / "static"

    @property
    def templates_dir(self) -> Path:
        return Path(__file__).resolve().parent / "templates"

    @property
    def fonts_dir(self) -> Path:
        return self.static_dir / "fonts"

    @property
    def swagger_dir(self) -> Path:
        return self.static_dir / "swagger"


@lru_cache
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
