# CB POS User Guide (Editorial Retail Playbook)

This folder holds the modular HTML/CSS source for the printable A4 **CB POS v1.5.0 User Guide** (`docs/UserGuide.pdf`), designed in the **Editorial Retail Playbook** style (warm alabaster paper, serif display headlines for English, bundled Noto Sans / Sinhala / Tamil typography, and large full-width screenshots).

## Directory Layout

```text
docs/user_guide/
├── README.md                  # This guide
├── styles.css                 # Shared A4 paged-media stylesheet (Style 3)
├── en/                        # English edition (canonical source)
│   ├── chapters_01_front.html # Cover, architecture overview, TOC
│   ├── chapters_02_...html    # Core chapters (#ch-1 .. #ch-17)
│   └── ...                    # Additional chapter bundles & colophon
├── si/                        # Optional Sinhala edition (same filenames & IDs)
├── ta/                        # Optional Tamil edition (same filenames & IDs)
└── _build/                    # Gitignored build artifacts & captured screenshots
    ├── <lang>/index.html      # Combined HTML rendered by headless Chrome
    └── screenshots/<lang>/    # Fresh 1440×900 dark-theme PNGs per language
```

`build_user_guide.py` reads all `docs/user_guide/<lang>/chapters_*.html` files in sorted filename order, inlines `styles.css`, resolves asset tokens to `file://` URIs, validates links/images/tokens, and prints the final PDF via headless Chrome.

## Quick Commands

### 1. Capture Screenshots

Uses an isolated temporary directory for `cbpos.db`, `settings.json`, `.encryption_key`, backups, and logs. Real shop data in the repo is never touched.

```bash
# English (default -> docs/user_guide/_build/screenshots/en)
uv run python scripts/capture_user_guide_screenshots.py --lang en

# Sinhala / Tamil
uv run python scripts/capture_user_guide_screenshots.py --lang si
uv run python scripts/capture_user_guide_screenshots.py --lang ta

# Custom output directory
uv run python scripts/capture_user_guide_screenshots.py --lang en --out /path/to/screenshots
```

### 2. Build the PDF

Requires Google Chrome or Chromium installed locally.

```bash
# English -> docs/UserGuide.pdf
uv run python scripts/build_user_guide.py --lang en

# Sinhala -> docs/UserGuide_si.pdf
uv run python scripts/build_user_guide.py --lang si

# Tamil -> docs/UserGuide_ta.pdf
uv run python scripts/build_user_guide.py --lang ta

# Custom screenshot dir and output path
uv run python scripts/build_user_guide.py --lang en \
  --screenshots docs/user_guide/_build/screenshots/en \
  --out docs/UserGuide.pdf
```

Before printing, the builder verifies:
- Zero unresolved `{{...}}` tokens remain in the combined HTML or CSS.
- Every `<img src="...">` resolves to an existing, non-empty file.
- Every internal anchor `href="#..."` resolves to a matching `id="..."`.
- Every `@font-face` `file://` font path exists on disk.

After printing, it inspects the PDF with `PyQt6.QtPdf.QPdfDocument` and reports page count, file size, and per-page character/visual balance, flagging any sparse pages (`< 250` characters and no embedded visual, excluding the cover).

## Asset Tokens

Do not hardcode machine-specific absolute paths inside HTML or CSS. Use these tokens, which `build_user_guide.py` resolves to `file://` URIs at build time:

| Token | Resolves To |
| --- | --- |
| `{{SCREENSHOTS}}` | `--screenshots` directory (default `docs/user_guide/_build/screenshots/<lang>`) |
| `{{LOGO_DARK}}` | `cbpos/assets/logo/01.png` |
| `{{LOGO_LIGHT}}` | `cbpos/assets/logo/02.png` |
| `{{FONTS_DIR}}` | `cbpos/assets/fonts` |

## Translation Guide (`si` / `ta`)

1. Copy `docs/user_guide/en/` to `docs/user_guide/si/` or `docs/user_guide/ta/`.
2. **Keep unchanged:**
   - Filenames (`chapters_*.html`)
   - CSS class names and HTML structure
   - All `{{TOKENS}}` (`{{SCREENSHOTS}}`, `{{LOGO_DARK}}`, `{{LOGO_LIGHT}}`, `{{FONTS_DIR}}`)
   - All chapter and section IDs (`#ch-1` through `#ch-17`, plus any internal anchors)
   - Screenshot filenames and keyboard shortcut codes (`F2`, `F5`, etc.)
3. Capture localized screenshots with `--lang si` or `--lang ta`.
4. `styles.css` automatically switches `html[lang="si"]` and `html[lang="ta"]` to the bundled **Noto Sans Sinhala** / **Noto Sans Tamil** font stacks, uses bold sans headings (instead of Latin serif/italic), and increases body `line-height` to `1.64` to prevent ascender/descender clipping.
5. Rebuild with `uv run python scripts/build_user_guide.py --lang si` (or `ta`) and review the per-page balance report for overflow or sparse trailing pages.

## Notes

- `docs/user_guide/_build/` is gitignored and regenerable.
- Sphinx excludes `user_guide/**` in `docs/conf.py` so these standalone HTML fragments do not interfere with the API documentation build.
