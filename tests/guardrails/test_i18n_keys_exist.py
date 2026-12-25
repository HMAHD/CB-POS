"""Guardrail: every static _t('<key>') call in cbpos/ must exist in cbpos/i18n/en.json."""

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EN_PATH = ROOT / "cbpos" / "i18n" / "en.json"


def _has_key(data: dict, key: str) -> bool:
    cur: object = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return isinstance(cur, str)


def test_all_static_translation_keys_exist_in_en_json():
    """Prevent raw dot-notation keys from shipping when _t() is called with missing keys."""
    en_data = json.loads(EN_PATH.read_text(encoding="utf-8"))
    missing: list[str] = []

    for py_file in sorted((ROOT / "cbpos").rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "_t"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                key = node.args[0].value
                if not _has_key(en_data, key):
                    rel = py_file.relative_to(ROOT)
                    has_default = any(kw.arg == "default" for kw in node.keywords)
                    note = " (default= is ignored by _t())" if has_default else ""
                    missing.append(f"{rel}:{node.lineno}: {key}{note}")

    assert not missing, "Missing i18n keys in cbpos/i18n/en.json:\n" + "\n".join(missing)
