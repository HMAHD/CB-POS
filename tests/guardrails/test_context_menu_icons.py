"""Guardrail: every QMenu.addAction call in cbpos/ui/ must supply an icon (#1050)."""

import ast
from pathlib import Path

UI_ROOT = Path(__file__).resolve().parents[2] / "cbpos" / "ui"
EXEMPT_PATH = UI_ROOT / "components" / "context_menu.py"


def _is_action_position_arg(node: ast.AST) -> bool:
    """True when node refers to QLineEdit.ActionPosition.* (leading/trailing line-edit icon)."""
    return "ActionPosition" in ast.unparse(node)


def _is_plain_text_expr(node: ast.AST) -> bool:
    """True when expression is clearly a plain string / _t(...) label rather than QIcon."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.Call):
        func_name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if func_name == "_t":
            return True
    if isinstance(node, ast.BinOp):
        return _is_plain_text_expr(node.left) or _is_plain_text_expr(node.right)
    return isinstance(node, ast.JoinedStr)


def _qaction_call_has_icon(call: ast.Call) -> bool:
    """True if QAction(...) call includes an icon as its first argument."""
    if not call.args:
        return False
    if len(call.args) >= 3:
        return True
    return not _is_plain_text_expr(call.args[0])


def _find_iconless_menu_actions(py_file: Path) -> list[str]:
    source = py_file.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(py_file))
    violations: list[str] = []
    rel = py_file.relative_to(UI_ROOT.parent.parent)

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        qaction_icons: dict[str, bool] = {}
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                val = node.value
                if isinstance(val, ast.Call):
                    cname = val.func.id if isinstance(val.func, ast.Name) else getattr(val.func, "attr", "")
                    if cname == "QAction":
                        qaction_icons[node.targets[0].id] = _qaction_call_has_icon(val)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "setIcon":
                if isinstance(node.func.value, ast.Name):
                    qaction_icons[node.func.value.id] = True

        for node in ast.walk(fn):
            if not (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "addAction"
            ):
                continue
            if any(_is_action_position_arg(arg) for arg in node.args):
                continue
            if len(node.args) >= 2:
                continue
            if len(node.args) == 1:
                arg0 = node.args[0]
                if isinstance(arg0, ast.Name) and qaction_icons.get(arg0.id) is True:
                    continue
            violations.append(f"{rel}:{node.lineno} calls addAction() without an icon")

    return violations


def test_all_context_menu_actions_have_icons():
    """Every QMenu.addAction outside context_menu.py must supply an icon."""
    violations: list[str] = []
    for py_file in sorted(UI_ROOT.rglob("*.py")):
        if py_file == EXEMPT_PATH:
            continue
        violations.extend(_find_iconless_menu_actions(py_file))

    assert not violations, (
        "Found iconless QMenu.addAction() call(s); use cbpos.ui.components.context_menu.build_menu():\n"
        + "\n".join(violations)
    )
