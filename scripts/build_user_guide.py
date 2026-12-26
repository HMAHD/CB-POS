"""Build the CB POS v1.5.0 Editorial Retail Playbook PDF from modular HTML chapters.

Combines sorted ``docs/user_guide/<lang>/chapters_*.html`` files with
``docs/user_guide/styles.css``, resolves ``{{TOKEN}}`` placeholders to ``file://``
URIs, validates tokens/images/fonts/internal links, prints an A4 PDF via headless
Chrome, and reports per-page character and visual balance using PyQt6's QtPdf.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

REPO_ROOT = Path(__file__).resolve().parent.parent
GUIDE_DIR = REPO_ROOT / "docs" / "user_guide"
STYLES_PATH = GUIDE_DIR / "styles.css"
LOGO_DARK_PATH = REPO_ROOT / "cbpos" / "assets" / "logo" / "01.png"
LOGO_LIGHT_PATH = REPO_ROOT / "cbpos" / "assets" / "logo" / "02.png"
FONTS_DIR = REPO_ROOT / "cbpos" / "assets" / "fonts"

MAC_CHROME_PATH = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
TOKEN_PATTERN = re.compile(r"\{\{[^}]+\}\}")
CSS_URL_PATTERN = re.compile(r'url\(["\']?(file://[^"\')]+)["\']?\)')

SPARSE_CHAR_THRESHOLD = 250
VISUAL_COVERAGE_THRESHOLD_PCT = 8.0


class _HtmlLinkAndAssetCollector(HTMLParser):
    """Collect element IDs, img sources, and internal href anchors."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.img_srcs: list[str] = []
        self.internal_hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        elem_id = attr_map.get("id", "").strip()
        if elem_id:
            self.ids.add(elem_id)
        if tag.lower() == "img":
            self.img_srcs.append(attr_map.get("src", "").strip())
        if tag.lower() in {"a", "area"}:
            href = attr_map.get("href", "").strip()
            if href.startswith("#") and len(href) > 1:
                self.internal_hrefs.append(href[1:])


def _file_uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    return Path(url2pathname(unquote(parsed.path)))


def _resolve_tokens(text: str, tokens: dict[str, str]) -> str:
    for token, value in tokens.items():
        text = text.replace(token, value)
    return text


def _find_chrome() -> str:
    if MAC_CHROME_PATH.is_file():
        return str(MAC_CHROME_PATH)
    for candidate in ("google-chrome", "chromium", "chromium-browser", "google-chrome-stable"):
        found = shutil.which(candidate)
        if found:
            return found
    raise FileNotFoundError(
        "Headless Chrome/Chromium not found. Install Google Chrome or Chromium and ensure it is on PATH."
    )


def _validate_document(html: str, css_resolved: str, build_dir: Path) -> None:
    """Validate tokens, image files, font files, and internal anchor links."""
    errors: list[str] = []

    # 1. Zero unresolved {{...}} tokens
    leftover_tokens = sorted(set(TOKEN_PATTERN.findall(html)))
    if leftover_tokens:
        errors.append(f"Unresolved template tokens: {', '.join(leftover_tokens)}")

    # 2. Parse HTML for ids, imgs, and internal hrefs
    collector = _HtmlLinkAndAssetCollector()
    collector.feed(html)

    # 3. Every <img src="..."> resolves to an existing non-empty file
    missing_imgs: list[str] = []
    empty_imgs: list[str] = []
    for src in collector.img_srcs:
        if not src:
            missing_imgs.append("<empty src>")
            continue
        if src.startswith("data:"):
            continue
        if src.startswith("file://"):
            img_path = _file_uri_to_path(src)
        elif src.startswith(("http://", "https://")):
            continue
        else:
            img_path = (build_dir / src).resolve()
        if not img_path.is_file():
            missing_imgs.append(f"{src} -> {img_path}")
        elif img_path.stat().st_size == 0:
            empty_imgs.append(f"{src} -> {img_path}")

    if missing_imgs:
        errors.append("Missing image files:\n  - " + "\n  - ".join(missing_imgs))
    if empty_imgs:
        errors.append("Empty (0-byte) image files:\n  - " + "\n  - ".join(empty_imgs))

    # 4. Every internal href="#..." resolves to an existing id="..."
    broken_links = sorted({target for target in collector.internal_hrefs if target not in collector.ids})
    if broken_links:
        errors.append("Broken internal anchors:\n  - " + "\n  - ".join(f"#{t}" for t in broken_links))

    # 5. Every file:// font URL in CSS exists
    missing_fonts: list[str] = []
    for font_uri in sorted(set(CSS_URL_PATTERN.findall(css_resolved))):
        font_path = _file_uri_to_path(font_uri)
        if not font_path.is_file() or font_path.stat().st_size == 0:
            missing_fonts.append(str(font_path))
    if missing_fonts:
        errors.append("Missing font files referenced by styles.css:\n  - " + "\n  - ".join(missing_fonts))

    if errors:
        raise RuntimeError("User guide validation failed:\n\n" + "\n\n".join(errors))

    print(
        f"[OK] Validation passed: {len(collector.img_srcs)} images, "
        f"{len(collector.internal_hrefs)} internal links, {len(collector.ids)} ids, 0 leftover tokens."
    )


def _compute_visual_coverage_pct(doc, page_index: int) -> float:
    """Estimate fraction of printable body area containing non-alabaster visuals."""
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QImage

    thumb = doc.render(page_index, QSize(140, 198))
    if thumb.isNull():
        return 0.0
    img = thumb.convertToFormat(QImage.Format.Format_RGB32)
    width, height = img.width(), img.height()
    # Ignore top 8% / bottom 8% bands so running headers/footers don't inflate coverage
    y_start = int(height * 0.08)
    y_end = int(height * 0.92)
    x_start = int(width * 0.05)
    x_end = int(width * 0.95)
    # Warm alabaster background (#FAF9F6)
    bg_r, bg_g, bg_b = 250, 249, 246
    non_bg = 0
    total = 0
    for y in range(y_start, y_end):
        for x in range(x_start, x_end):
            pixel = img.pixel(x, y)
            r = (pixel >> 16) & 0xFF
            g = (pixel >> 8) & 0xFF
            b = pixel & 0xFF
            dist = abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b)
            # Threshold skips soft alabaster/stone fills while counting text, borders, SVGs, screenshots
            if dist > 48:
                non_bg += 1
            total += 1
    if total == 0:
        return 0.0
    return (non_bg / total) * 100.0


def _inspect_pdf(pdf_path: Path) -> None:
    """Inspect generated PDF page count, file size, and per-page balance via QtPdf."""
    size_mb = pdf_path.stat().st_size / (1024 * 1024)
    try:
        from PyQt6.QtCore import QCoreApplication
        from PyQt6.QtPdf import QPdfDocument
    except ImportError:
        print(f"[INFO] PDF written: {pdf_path} ({size_mb:.2f} MB) — PyQt6.QtPdf unavailable for page audit.")
        return

    app = QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
    _ = app

    doc = QPdfDocument(None)
    status = doc.load(str(pdf_path))
    if status != QPdfDocument.Error.None_:
        print(f"[WARN] Could not open PDF via QPdfDocument (status={status}). File size: {size_mb:.2f} MB.")
        return

    page_count = doc.pageCount()
    print(f"\nPDF Summary: {pdf_path}")
    print(f"  Pages: {page_count}  |  Size: {size_mb:.2f} MB")
    print(f"  {'Page':>4s}  {'Chars':>6s}  {'Visual%':>7s}  Status")
    print(f"  {'----':>4s}  {'-----':>6s}  {'-------':>7s}  ------")

    sparse_pages: list[int] = []
    for i in range(page_count):
        chars = len(doc.getAllText(i).text().strip())
        visual_pct = _compute_visual_coverage_pct(doc, i)
        is_cover = i == 0
        if is_cover:
            label = "COVER"
        elif chars < SPARSE_CHAR_THRESHOLD and visual_pct < VISUAL_COVERAGE_THRESHOLD_PCT:
            label = "SPARSE"
            sparse_pages.append(i + 1)
        else:
            label = "OK"
        print(f"  {i + 1:4d}  {chars:6d}  {visual_pct:6.1f}%  {label}")

    doc.close()

    if sparse_pages:
        print(f"\n[WARN] Sparse pages detected (chars < {SPARSE_CHAR_THRESHOLD}, no visual): {sparse_pages}")
    else:
        print("\n[OK] Zero sparse pages detected.")


_CHROME_TEXT = {
    "en": {
        "title": "CB POS v1.5.0 User Guide (EN)",
        "header_left": "CB POS Playbook · Edition 1.5.0",
        "header_tracking": "0.08em",
        "header_transform": "uppercase",
        "footer_left": "Ceylon Byte (Pvt) Ltd · Offline-First · Zero Telemetry",
        "page_prefix": "Page ",
        "page_sep": " of ",
        "chrome_font": '"Noto Sans", sans-serif',
    },
    "si": {
        "title": "CB POS පරිශීලක අත්පොත · 1.5.0 (SI)",
        "header_left": "CB POS පරිශීලක අත්පොත · 1.5.0",
        "header_tracking": "0",
        "header_transform": "none",
        "footer_left": "Ceylon Byte (Pvt) Ltd · 100% නොබැඳි · දත්ත රැස් නොකරයි",
        "page_prefix": "පිටුව ",
        "page_sep": " / ",
        "chrome_font": '"Noto Sans Sinhala", "Noto Sans", sans-serif',
    },
    "ta": {
        "title": "CB POS பயனர் வழிகாட்டி · 1.5.0 (TA)",
        "header_left": "CB POS பயனர் வழிகாட்டி · 1.5.0",
        "header_tracking": "0",
        "header_transform": "none",
        "footer_left": "Ceylon Byte (Pvt) Ltd · 100% ஆஃப்லைன் · தரவு சேகரிப்பில்லை",
        "page_prefix": "பக்கம் ",
        "page_sep": " / ",
        "chrome_font": '"Noto Sans Tamil", "Noto Sans", sans-serif',
    },
}


def _build_html(lang: str, screenshots_dir: Path, styles_text: str, chapters: list[Path]) -> tuple[str, str]:
    chrome = _CHROME_TEXT.get(lang, _CHROME_TEXT["en"])
    tokens = {
        "{{SCREENSHOTS}}": screenshots_dir.resolve().as_uri().rstrip("/"),
        "{{LOGO_DARK}}": LOGO_DARK_PATH.resolve().as_uri(),
        "{{LOGO_LIGHT}}": LOGO_LIGHT_PATH.resolve().as_uri(),
        "{{FONTS_DIR}}": FONTS_DIR.resolve().as_uri().rstrip("/"),
        "{{HEADER_LEFT}}": chrome["header_left"],
        "{{HEADER_TRACKING}}": chrome["header_tracking"],
        "{{HEADER_TRANSFORM}}": chrome["header_transform"],
        "{{FOOTER_LEFT}}": chrome["footer_left"],
        "{{PAGE_PREFIX}}": chrome["page_prefix"],
        "{{PAGE_SEP}}": chrome["page_sep"],
        "{{CHROME_FONT}}": chrome["chrome_font"],
    }

    css_resolved = _resolve_tokens(styles_text, tokens)
    chapter_bodies = [path.read_text(encoding="utf-8") for path in chapters]
    combined_body = _resolve_tokens("\n\n".join(chapter_bodies), tokens)

    # Display serif webfont for English cover/chapter titles; gracefully falls back to Baskerville/Georgia offline.
    remote_font_link = ""
    if lang == "en":
        remote_font_link = (
            '<link rel="preconnect" href="https://fonts.googleapis.com">\n'
            '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n'
            '<link href="https://fonts.googleapis.com/css2?family=Instrument+Serif:ital@0;1&display=swap" '
            'rel="stylesheet">\n'
        )

    html = (
        f"<!doctype html>\n"
        f'<html lang="{lang}">\n'
        f"<head>\n"
        f'<meta charset="utf-8">\n'
        f'<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{chrome['title']}</title>\n"
        f"{remote_font_link}"
        f"<style>\n{css_resolved}\n</style>\n"
        f"</head>\n"
        f"<body>\n{combined_body}\n</body>\n"
        f"</html>\n"
    )
    return html, css_resolved


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build CB POS v1.5.0 User Guide PDF via headless Chrome.")
    parser.add_argument(
        "--lang",
        choices=("en", "si", "ta"),
        default="en",
        help="Language edition to build (default: en).",
    )
    parser.add_argument(
        "--screenshots",
        type=Path,
        default=None,
        help="Directory containing captured PNG screenshots (default: docs/user_guide/_build/screenshots/<lang>).",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output PDF path (default: docs/UserGuide.pdf for en, docs/UserGuide_<lang>.pdf for si/ta).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    lang: str = args.lang

    lang_dir = GUIDE_DIR / lang
    if not lang_dir.is_dir():
        print(f"[ERROR] Source directory not found: {lang_dir}", file=sys.stderr)
        return 1

    chapters = sorted(lang_dir.glob("chapters_*.html"))
    if not chapters:
        print(f"[ERROR] No chapters_*.html files found in {lang_dir}", file=sys.stderr)
        return 1

    if not STYLES_PATH.is_file():
        print(f"[ERROR] Stylesheet not found: {STYLES_PATH}", file=sys.stderr)
        return 1

    screenshots_dir = args.screenshots
    if screenshots_dir is None:
        screenshots_dir = GUIDE_DIR / "_build" / "screenshots" / lang
    elif not screenshots_dir.is_absolute():
        screenshots_dir = (REPO_ROOT / screenshots_dir).resolve()

    out_pdf = args.out
    if out_pdf is None:
        pdf_name = "UserGuide.pdf" if lang == "en" else f"UserGuide_{lang}.pdf"
        out_pdf = REPO_ROOT / "docs" / pdf_name
    elif not out_pdf.is_absolute():
        out_pdf = (REPO_ROOT / out_pdf).resolve()

    build_dir = GUIDE_DIR / "_build" / lang
    build_dir.mkdir(parents=True, exist_ok=True)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)

    styles_text = STYLES_PATH.read_text(encoding="utf-8")
    html, css_resolved = _build_html(lang, screenshots_dir, styles_text, chapters)

    try:
        _validate_document(html, css_resolved, build_dir)
    except RuntimeError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    build_html = build_dir / "index.html"
    build_html.write_text(html, encoding="utf-8")
    print(f"[OK] Wrote combined HTML ({len(chapters)} chapters): {build_html}")

    try:
        chrome_bin = _find_chrome()
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    cmd = [
        chrome_bin,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--no-pdf-header-footer",
        "--virtual-time-budget=15000",
        f"--print-to-pdf={out_pdf}",
        build_html.resolve().as_uri(),
    ]
    print(f"[INFO] Printing PDF via headless Chrome -> {out_pdf}")
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0 or not out_pdf.is_file() or out_pdf.stat().st_size == 0:
        print(f"[ERROR] Chrome PDF export failed (exit={result.returncode}).", file=sys.stderr)
        if result.stderr:
            print(result.stderr.strip(), file=sys.stderr)
        return 1

    _inspect_pdf(out_pdf)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
