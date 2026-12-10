"""Shared pytest fixtures creating isolated temp directories and SQLite databases."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from backend.config import Settings
from backend.main import create_app


@pytest.fixture
def app_settings(tmp_path: Path) -> Settings:
    """Isolated settings per test using a temporary SQLite DB and shared local `./models`."""
    project_models = Path(__file__).resolve().parent.parent / "models"
    return Settings(
        database_url=f"sqlite:///{(tmp_path / 'test_invoice.db').as_posix()}",
        upload_dir=tmp_path / "uploads",
        pdf_cache_dir=tmp_path / "pdf_cache",
        model_dir=project_models,
        rate_limit_enabled=False,
        enable_scan_warmup=False,
        cleanup_interval_seconds=3600,
    )


@pytest.fixture
def client(app_settings: Settings):
    app = create_app(app_settings)
    with TestClient(app) as tc:
        yield tc


def make_synthetic_invoice_png(
    lines: list[str] | None = None,
    width: int = 900,
    height: int = 420,
) -> bytes:
    """Render a clean high-contrast synthetic invoice PNG with Pillow and bundled DejaVuSans font."""
    lines = lines or [
        "ACME SUPPLIES",
        "Invoice No: BILL-1042",
        "Date: 2026-10-15",
        "Item                  Qty   Rate    Amount",
        "Wireless Mouse        2     25.00   50.00",
        "USB-C Hub             1     40.00   40.00",
        "Total: 90.00",
    ]
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font_path = (
        Path(__file__).resolve().parent.parent
        / "backend"
        / "static"
        / "fonts"
        / "DejaVuSans.ttf"
    )
    font = ImageFont.truetype(str(font_path), 24) if font_path.exists() else ImageFont.load_default()
    y = 28
    for ln in lines:
        draw.text((32, y), ln, fill=(0, 0, 0), font=font)
        y += 46

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
