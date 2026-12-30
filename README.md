# CB POS - Industrial Retail System

![CB POS Logo](cbpos/assets/logo/CBPOS_Banner.png)

[![Version](https://img.shields.io/badge/Version-1.5.0-00BCEB?style=flat-square)](CHANGELOG.md)
[![License](https://img.shields.io/badge/License-GPLv3-2E8B57?style=flat-square)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square)](pyproject.toml)

**CB POS** is a high-performance, industrial-grade Point of Sale system designed for the Sri Lankan retail market. Built with Python and PyQt6, it prioritizes speed, stability, and offline capability.

**Free and open-source software** (GPLv3) for small-to-medium shop owners — grocery, pharmacy, hardware, clothing, electronics, and more.

📖 **New to CB POS?** Read the complete A–Z User Guide in **[English](docs/UserGuide.pdf)** · **[සිංහල](docs/UserGuide_si.pdf)** · **[தமிழ்](docs/UserGuide_ta.pdf)** covering setup, daily checkout, inventory, warranty, tax invoices, reports, and troubleshooting.

## Features

### Core Operations
- **Zero-Latency Checkout**: Optimized for sub-50ms barcode scans and instant UI transitions.
- **Keyboard-First Design**: Full operation without a mouse for maximum cashier efficiency.
- **Offline-First**: 100% local database (SQLite) ensures operations never stop, even without internet.
- **Power-Cut Bill Autosave**: Interrupted carts are continuously autosaved and recovered after unexpected shutdowns or power cuts.

### Inventory & Financials
- **Advanced Inventory**: Composite items (bundles), weighted products (kg/g), stock take/count, and **Batch/Expiry FEFO tracking**.
- **Stock Auditing**: Comprehensive `StockMovement` and `InventoryLog` trail tracks every stock change with reasons.
- **Financial Accountability**: Shift management (start/end float), cash movement tracking (petty cash, safe drops).
- **Purchase Orders & GRN**: Supplier management with purchase-unit conversion, PO → GRN lifecycle, auto stock increase, and weighted average cost (AVCO) calculation.
- **Price Lists & Daily Price Board**: Tiered pricing, bulk adjustments, promotions, and quick barcode label printing.
- **Credit Book**: Customer credit tracking with statements, aging, and payment recording.
- **Warranty & Repairs**: Warranty policies, per-unit serial capture, claims board, supplier RMA waybills, extended plans, and warranty reporting.
- **Feature Flags & Shop Presets**: Tailor visible modules per shop type (general retail, pharmacy, electronics, hardware, etc.).

### Hardware Integration
- **Direct Hardware Control**: Native support for ESC/POS thermal printers and USB barcode scanners.
- **Multilingual Receipts**: Print receipts in Sinhala, Tamil, or English (independent of UI language).
- **Label Printing**: Product label generation and printing.

### Security & Compliance
- **RBAC**: Role-Based Access Control (Admin, Manager, Cashier) with granular permissions.
- **Audit Trails**: Detailed logs for all critical actions (voids, price overrides, logins).
- **Sri Lankan Tax Compliance**: Built-in VAT (18%) and SSCL (2.5%) backward calculation from MRP (disabled by default until "VAT registered" is enabled in settings).
- **Manager Override**: Permission elevation for restricted operations.

### Internationalization (i18n)
- **Trilingual Support**: English, Sinhala (සිංහල), Tamil (தமிழ்).
- **4,129 Translation Keys**: 98% translated in both Sinhala (4,060) and Tamil (4,054) in casual, native-speaker register — remaining keys are intentional (brand names, VAT/SSCL/TIN abbreviations, format placeholders).
- **Language Selection**: Clean language switching (prompts to restart the application to apply the chosen locale across all screens).
- **Independent Receipt Language**: Print receipts in a different language than the UI.
- **Format Parameter Safety**: Validated `{parameter}` interpolation across all translations (`scripts/validate_translations.py --strict`).

### Reporting & Export
- **Reports Catalog Hub (23 Reports)**: Sales (6), Inventory (2), Financial (6), Audit (4), and Warranty (5) — including Sales by Product and Discounts/Overrides.
- **Unified Export & Email**: Corporate Navy PDF, Excel, CSV, and print templates, plus HarfBuzz-shaped vector Sinhala/Tamil A4 invoices and a redesigned `EmailReportDialog`.
- **Dashboard**: Real-time KPIs with date filters, top products, low stock and expiring batch alerts.

## Tech Stack

- **Language**: Python 3.12+
- **GUI Framework**: PyQt6
- **Database**: SQLite with SQLAlchemy 2.0 (ORM) | PostgreSQL for multi-terminal
- **Migrations**: Alembic (70 migrations)
- **Hardware**: `python-escpos`, `pyusb`
- **Reports & Shaping**: `pandas`, `xlsxwriter`, `xhtml2pdf`, `reportlab`, `uharfbuzz`
- **Quality Assurance**: `pytest` (4,375 tests across 563 files), `ruff` (lint + format), `pre-commit`
- **Packaging**: PyInstaller + 64-bit Inno Setup (Windows 10+ installer)
- **Dependency Management**: [`uv`](https://docs.astral.sh/uv/)
- **Docs**: Sphinx API reference + A–Z [User Guide (PDF)](docs/UserGuide.pdf)

## Installation

### Windows shops and existing testers

[Download CBPOSSetup-1.5.0.exe](https://github.com/ceybyte/cbpos-releases/releases/download/v1.5.0/CBPOSSetup-1.5.0.exe). If you installed an earlier 1.5.0 build, run this installer manually. The update checker only offers higher version numbers.

Back up your shop, close CB POS on every terminal and install over the existing copy. Keep the database, settings and encryption key together. Never delete the database to bypass an upgrade error. For a network shop, back up the server first and upgrade the main PC before the terminals. After upgrading, check the last sale and stock balances before resuming checkout.

### Running from source

1. **Clone the Repository**
    ```bash
    git clone https://github.com/HMAHD/cb-pos.git
    cd cb-pos
    ```

2. **Install [uv](https://docs.astral.sh/uv/)** (if you don't already have it)
    ```bash
    # macOS/Linux
    curl -LsSf https://astral.sh/uv/install.sh | sh
    # Windows
    powershell -c "irm https://astral.sh/uv/install.ps1 | iex"
    ```

3. **Install Dependencies**
    ```bash
    uv sync
    ```
    This creates `.venv` and installs the exact versions pinned in `uv.lock`. No manual `venv`/`activate` step needed — prefix commands with `uv run`, or activate `.venv` as usual if you prefer.

4. **Initialize Database**
    ```bash
    # Recommended: Fresh database with sample data
    uv run python scripts/seed.py

    # Alternative: Alembic migrations (for existing databases)
    uv run alembic upgrade head
    ```

5. **Configuration**
    Copy the example settings file and update it with your local configuration:
    ```bash
    cp settings.json.example settings.json
    ```

## Usage

### Running the App
```bash
uv run python main.py
```

### Default Credentials
- **Admin**: `admin` / `1234`
- **Manager**: `manager` / `5678`
- **Cashier**: `cashier` / `0000`

### Building Executable
```bash
uv run pyinstaller cbpos.spec
# Output: dist/cbpos executable
```

### Code Quality Checks
```bash
uv run pre-commit run --all-files
```

### Running Tests
```bash
export QT_QPA_PLATFORM=offscreen  # Linux/Mac headless
# Fast loop (domain + guardrails)
uv run python -m pytest -m "domain or guardrails" -q -n auto
# Full suite (all 4 layers)
uv run python -m pytest -q -n auto
```

### Translation Validation
```bash
uv run python scripts/validate_translations.py          # Report issues
uv run python scripts/validate_translations.py --strict  # Fail on issues (CI)
```

## Project Structure

```text
cbpos/
├── assets/             # Icons, fonts (Noto Sans EN/SI/TA), logos
├── i18n/               # Translation files (en.json, si.json, ta.json — 4,129 keys)
├── core/               # Business Logic & Data Layer
│   ├── models/         # 56 SQLAlchemy tables (5 files)
│   ├── services/       # 91 business services
│   ├── reports/        # 23 report definitions (5 categories)
│   └── database.py     # Singleton DB connection
├── infrastructure/     # Hardware & External Systems
│   ├── hardware/       # ESC/POS printer & barcode scanner drivers
│   └── ...             # Session watchdog, resource loader, input manager
├── ui/                 # Presentation Layer
│   ├── views/          # 39 main screens & subviews
│   ├── dialogs/        # 78 popup dialogs
│   ├── widgets/        # 26 reusable components
│   └── styles/         # QSS themes (dark + light)
├── main.py             # Entry point
├── alembic/            # 70 database migrations
├── installer/          # 64-bit Inno Setup installer script & assets
├── scripts/            # Seed, validation, release utilities
└── tests/              # 563 test files (4,375 tests: domain/guardrails/ui/integration)
```

## Documentation

| Doc | What it covers |
|-----|-----------------|
| [docs/UserGuide.pdf](docs/UserGuide.pdf) | Complete A–Z end-user manual — English ([සිංහල](docs/UserGuide_si.pdf) · [தமிழ்](docs/UserGuide_ta.pdf)) |
| [docs/onboarding.md](docs/onboarding.md) | New-contributor setup walkthrough |
| [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md) | Full architecture reference — layers, boot sequence, module map |
| [docs/Roadmap.md](docs/Roadmap.md) | Feature roadmap and phase status |
| [docs/TAX.md](docs/TAX.md) | Sri Lankan VAT/SSCL backward-calculation reference |
| [docs/adr/](docs/adr/) | Architecture Decision Records |
| [PRODUCT.md](PRODUCT.md) | Product context — users, positioning, principles |
| [CHANGELOG.md](CHANGELOG.md) | Version history |
| [SECURITY.md](SECURITY.md) | Vulnerability reporting policy |
| [docs/archive/](docs/archive/) | Superseded project-inception planning docs (historical only) |

A full Sphinx API reference (auto-generated from docstrings across all of `cbpos/`, 98.8% coverage) builds on every push to `main` via `docs.yml` and uploads as a CI artifact. Download the `sphinx-docs` artifact from the workflow run, or build it locally:
```bash
QT_QPA_PLATFORM=offscreen uv run sphinx-apidoc -f -o docs/api cbpos --separate --module-first
uv run sphinx-build -b html docs docs/_build/html
```

## License

CB POS is free and open source software licensed under the **GNU General Public License v3.0 (GPLv3)**.
See the [LICENSE](LICENSE) file for the full license text.

In accordance with GPLv3, complete corresponding source code is provided for every binary release at:
`https://github.com/HMAHD/CB-POS/tree/v{version}`
