"""
One-time offline setup script to download OCR models into `./models/`
and verify vendored Swagger UI assets.

Run once while online:
    python scripts/download_models.py

After completion, the application runs completely offline (`HF_HUB_OFFLINE=1`,
`TRANSFORMERS_OFFLINE=1`, `download_enabled=False`).
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.request
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT_DIR / "models"
EASYOCR_DIR = MODELS_DIR / "easyocr"
EASYOCR_USER_DIR = EASYOCR_DIR / "user_network"
SWAGGER_DIR = ROOT_DIR / "backend" / "static" / "swagger"

SWAGGER_ASSETS = {
    "swagger-ui-bundle.js": "https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui-bundle.js",
    "swagger-ui.css": "https://unpkg.com/swagger-ui-dist@5.17.14/swagger-ui.css",
    "favicon-32x32.png": "https://unpkg.com/swagger-ui-dist@5.17.14/favicon-32x32.png",
}


def download_easyocr_models(languages: list[str]) -> list[Path]:
    # Ensure offline env flags are NOT blocking this initial download script
    os.environ["HF_HUB_OFFLINE"] = "0"
    os.environ["TRANSFORMERS_OFFLINE"] = "0"

    EASYOCR_DIR.mkdir(parents=True, exist_ok=True)
    EASYOCR_USER_DIR.mkdir(parents=True, exist_ok=True)

    import easyocr  # noqa: PLC0415

    print(f"[download_models] Downloading EasyOCR models for {languages} into {EASYOCR_DIR} ...")
    easyocr.Reader(
        languages,
        gpu=False,
        model_storage_directory=str(EASYOCR_DIR),
        user_network_directory=str(EASYOCR_USER_DIR),
        download_enabled=True,
        verbose=True,
    )
    files = sorted(p for p in EASYOCR_DIR.glob("*.pth") if p.is_file())
    if not files:
        raise RuntimeError(f"Expected .pth model files in {EASYOCR_DIR}, found none")
    return files


def ensure_swagger_assets() -> None:
    SWAGGER_DIR.mkdir(parents=True, exist_ok=True)
    for filename, url in SWAGGER_ASSETS.items():
        dest = SWAGGER_DIR / filename
        if dest.exists() and dest.stat().st_size > 0:
            continue
        print(f"[download_models] Downloading vendored Swagger asset {filename} ...")
        urllib.request.urlretrieve(url, dest)


def main() -> int:
    parser = argparse.ArgumentParser(description="Download offline OCR models and UI assets.")
    parser.add_argument(
        "--languages",
        nargs="+",
        default=["en"],
        help="EasyOCR language codes to download (default: en)",
    )
    parser.add_argument(
        "--skip-swagger",
        action="store_true",
        help="Skip downloading Swagger UI assets if already vendored",
    )
    args = parser.parse_args()

    files = download_easyocr_models(args.languages)
    if not args.skip_swagger:
        ensure_swagger_assets()

    print("[download_models] Success! Downloaded model files:")
    for f in files:
        print(f"  - {f.relative_to(ROOT_DIR)} ({f.stat().st_size / (1024 * 1024):.2f} MB)")
    print("[download_models] App is ready for 100% offline execution.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
