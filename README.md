# Self-Hosted Invoice & Bill Maker (Offline FastAPI Backend)

A fully self-hosted, offline-first FastAPI backend for scanning bills/receipts via local OCR, parsing line items deterministically, managing clients/invoices with integer-minor-unit `Decimal` accounting, and generating PDFs with embedded QR codes.

## Key Guarantees
- **Zero runtime external dependencies**: no paid APIs, no cloud calls, no CDN requests (`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, EasyOCR `download_enabled=False`, vendored `/docs` Swagger UI, embedded `DejaVuSans` fonts).
- **Authoritative money math**: `Decimal` with `ROUND_HALF_UP` stored as integer minor units; atomic SQLite `BEGIN IMMEDIATE` invoice numbering with financial-year reset.
- **Performance**: Lifespan OCR/PDF singletons with warmup, SHA-256 SQLite scan cache, bounded semaphore concurrency protection (`429` + `Retry-After`), SQLite WAL mode + FTS5 search, `(invoice_id, updated_at)` PDF disk cache, `FileResponse` streaming, and JSON-only GZip compression.

---

## Setup Instructions

### 1. Create Virtual Environment & Install Python Dependencies

**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

*(Optional faster CPU-only PyTorch install on Linux/Windows before `pip install -r requirements.txt`)*:
```bash
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

### 2. WeasyPrint System Libraries (with Automatic ReportLab Fallback)

The backend defaults to `PDF_ENGINE=auto`, which uses **WeasyPrint** when native Pango/Cairo/GObject libraries are available and automatically falls back to **ReportLab** (with embedded `DejaVuSans.ttf` supporting `₹`, `$`, `€`, `£`) when they are absent.

- **Ubuntu / Debian:**
  ```bash
  sudo apt-get update && sudo apt-get install -y \
    libpango-1.0-0 libpangocairo-1.0-0 libpangoft2-1.0-0 \
    libgdk-pixbuf-2.0-0 libffi-dev shared-mime-info fonts-dejavu-core
  ```
- **macOS (Homebrew):**
  ```bash
  brew install pango gdk-pixbuf libffi
  ```
- **Windows:**
  - Zero extra setup needed if using the automatic **ReportLab** fallback (works out of the box).
  - To enable WeasyPrint on Windows, install the GTK3 / MSYS2 runtime (`pacman -S mingw-w64-x86_64-pango` or GTK3-Runtime Win64) and ensure its `bin` folder is on `PATH`.

### 3. Download Models Once (Required While Online)

```bash
python scripts/download_models.py
```

After this completes, `./models/easyocr/` holds the local models and the server runs with internet completely disconnected.

### 4. Configure & Run

```bash
cp .env.example .env   # PowerShell: Copy-Item .env.example .env
uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

- Open Web App UI: `http://127.0.0.1:8000/` (accepts Photos, PNG, PDF, or raw text and outputs PDF + PNG)
- Open Offline API Docs: `http://127.0.0.1:8000/docs`

### 5. Key Endpoints

| Method & Path | Purpose |
|---|---|
| `GET /` | Offline LedgerPress Web App |
| `POST /api/scan-document` | Scan photo/PNG/PDF/text file or raw form text |
| `POST /api/scan-image` / `POST /api/parse-text` | Scan image or parse raw text |
| `POST/GET /api/invoices`, `GET/PUT/DELETE /api/invoices/{id}` | Authoritative invoice CRUD & FTS5 search |
| `PATCH /api/invoices/{id}/status`, `GET /api/invoices/stats` | Quick status transition & KPI summary |
| `GET /api/invoices/{id}/pdf`, `GET /api/invoices/{id}/png` | Cached PDF & 200 DPI PNG photo rendering |
| `POST /api/invoices/generate-pdf`, `POST /api/invoices/generate-png` | Ephemeral unsaved PDF & PNG preview |
| `GET /api/invoices/export.csv` | Formula-safe CSV export |
| `GET/PUT /api/business-profile`, `CRUD /api/clients` | Issuer profile & client directory |
| `GET /api/health` | OCR/PDF engine, DB, uptime & cache status |

### 6. Run Test Suite

```bash
pytest -v
```
