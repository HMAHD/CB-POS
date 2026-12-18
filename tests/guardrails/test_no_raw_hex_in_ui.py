"""Guardrail: UI Python modules must use D20 theme tokens instead of raw hex literals (#974).

Only an explicit, shrinking allow-list of palette definitions, print/paper
renderers, data-chart palettes, and user-chosen swatch defaults may contain
``#RRGGBB`` strings.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
UI_ROOT = REPO_ROOT / "cbpos" / "ui"
_HEX_RE = re.compile(r"#[0-9A-Fa-f]{6}\b")

# Explicit allow-list — shrink this set over time, never expand it.
JUSTIFIED_HEX_FILES: frozenset[str] = frozenset(
    {
        "cbpos/ui/styles/tokens.py",
        "cbpos/ui/resources/status_colors.py",
        "cbpos/ui/widgets/charts.py",
        "cbpos/ui/dialogs/label_preview_dialog.py",
        "cbpos/ui/widgets/receipt_preview_widget.py",
        "cbpos/ui/workers.py",
        "cbpos/ui/dialogs/category_dialog.py",
        "cbpos/ui/dialogs/category_manager.py",
        "cbpos/ui/dialogs/product_editor.py",
        "cbpos/ui/views/user_view.py",
    }
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _files_with_hex_literals() -> dict[str, list[tuple[int, str]]]:
    found: dict[str, list[tuple[int, str]]] = {}
    for py_file in sorted(UI_ROOT.rglob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        doc_ids = _docstring_nodes(tree)
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        hits: list[tuple[int, str]] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
                for match in _HEX_RE.findall(node.value):
                    hits.append((node.lineno, match))
        if hits:
            found[rel] = hits
    return found


def test_only_justified_ui_files_contain_hex_literals():
    actual = _files_with_hex_literals()
    unexpected = sorted(set(actual) - JUSTIFIED_HEX_FILES)
    assert not unexpected, (
        "Disallowed raw hex literals found outside theme tokens / justified renderers:\n"
        + "\n".join(f"  {path}: {actual[path]}" for path in unexpected)
    )
    stale = sorted(JUSTIFIED_HEX_FILES - set(actual))
    assert not stale, (
        "JUSTIFIED_HEX_FILES has entries with zero remaining hex literals (shrink the allow-list): " + ", ".join(stale)
    )
