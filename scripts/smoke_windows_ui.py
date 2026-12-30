"""Drive the real installed app through Windows UI Automation on a disposable runner."""

import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic.script import ScriptDirectory
from pywinauto import Desktop

PIN = "482913"


def exercise(exe, root, mode, first):
    profile = root / "CB POS"
    db = profile / "cbpos.db"
    env = dict(os.environ, LOCALAPPDATA=str(root), QT_ACCESSIBILITY="1")
    env.pop("PYTHONPATH", None)
    env.pop("QT_QPA_PLATFORM", None)
    desktop = Desktop(backend="uia")
    process = subprocess.Popen([exe], cwd=root, env=env)

    def wait(check, label):
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Application exited during {label}: {process.returncode}")
            value = check()
            if value:
                return value
            time.sleep(0.25)
        raise TimeoutError(f"Timed out waiting for {label}")

    def controls(kind, name=None):
        return [
            c
            for w in desktop.windows(process=process.pid)
            for c in w.descendants(control_type=kind)
            if c.is_visible() and c.is_enabled() and (name is None or c.window_text() == name)
        ]

    def click(name):
        wait(lambda: controls("Button", name), name)[0].invoke()

    def edits(count):
        def inputs():
            fields = controls("Edit")
            return sorted(fields, key=lambda c: c.rectangle().top) if len(fields) == count else None

        return wait(inputs, f"{count} input fields")

    def login_count():
        with closing(sqlite3.connect(db)) as conn:
            return conn.execute("select count(*) from audit_logs where event_type='LOGIN'").fetchone()[0]

    try:
        if first:
            edits(4)[0].type_keys("TestShop")
            for step in ("Step 2 of 4 - Shop Type", "Step 3 of 4 - Hardware Setup", "Step 4 of 4 - Security"):
                click("Next")
                wait(lambda step=step: controls("Text", step), step)
                print(mode, step, flush=True)
            for field in edits(2):
                field.type_keys(PIN)
            click("Finish")
            click("Start Fresh" if mode == "empty" else "Load Demo Data")
        wait(lambda: controls("Button", "1"), "visible login keypad")
        pin = edits(1)[0]
        before = login_count()
        pin.type_keys(PIN + "{ENTER}")
        wait(lambda: login_count() > before, "authenticated session")
        wait(lambda: not controls("Button", "1"), "leaving login")
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("select version_num from alembic_version").fetchone() == (
                ScriptDirectory("alembic").get_current_head(),
            )
            assert conn.execute("pragma integrity_check").fetchone() == ("ok",)
            assert not conn.execute("pragma foreign_key_check").fetchall()
            counts = tuple(
                conn.execute(f"select count(*) from {table}").fetchone()[0] for table in ("users", "products", "sales")
            )
            if mode == "legacy":
                assert counts == (1, 1, 1)
                assert conn.execute("SELECT stock_qty FROM products WHERE id=12").fetchone() == (8,)
                assert conn.execute("SELECT amount FROM sale_payments WHERE sale_id=30").fetchone() == (250,)
            elif mode == "empty":
                assert counts == (1, 0, 0)
            else:
                assert counts[0] == 4 and counts[1] >= 85 and counts[2] >= 90
            return counts
    except Exception:
        for window in desktop.windows(process=process.pid):
            print(
                window.window_text(),
                [
                    (c.element_info.control_type, c.window_text())
                    for c in window.descendants()
                    if c.is_visible() and c.element_info.control_type in ("Button", "Text")
                ][:40],
            )
        raise
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=15)
        log = profile / "logs" / "cbpos.log"
        if log.exists():
            text = log.read_text(encoding="utf8")
            if any(
                term in text for term in ("CRITICAL", "Could not stamp", "ModuleNotFoundError", "Auto-migration failed")
            ):
                raise RuntimeError(text[-2500:])


if __name__ == "__main__":
    for mode in ("empty", "demo"):
        with TemporaryDirectory(prefix="CB POS 90% café ") as temp:
            root = Path(temp)
            profile = root / "CB POS"
            initial = exercise(sys.argv[1], root, mode, True)
            key = profile / ".encryption_key"
            saved_key = key.read_bytes() if key.exists() else None
            if mode == "demo":
                with closing(sqlite3.connect(profile / "cbpos.db")) as conn:
                    conn.execute("drop table alembic_version")
                    conn.commit()
            assert exercise(sys.argv[1], root, mode, False) == initial
            assert saved_key is None or key.read_bytes() == saved_key
            assert "TestShop" in (profile / "settings.json").read_text(encoding="utf8")
            print(mode, "setup, login and restart verified", initial)

            if mode == "empty":
                # Keep the wizard settings but start with an unstamped historical shop.
                legacy = root / "legacy" / "CB POS"
                legacy.mkdir(parents=True)
                for name in ("settings.json", ".encryption_key"):
                    if (profile / name).exists():
                        shutil.copy2(profile / name, legacy / name)
                with closing(sqlite3.connect(profile / "cbpos.db")) as current:
                    digest = current.execute("SELECT pin_hash FROM users WHERE username='admin'").fetchone()[0]
                with closing(sqlite3.connect(legacy / "cbpos.db")) as old:
                    old.executescript(Path("tests/fixtures/schema_v130.sql").read_text(encoding="utf-8"))
                    old.execute("INSERT INTO roles VALUES (42, 'Admin', 9, CURRENT_TIMESTAMP)")
                    old.execute(
                        "INSERT INTO users VALUES (7, 'admin', ?, 42, 1, 0, NULL, CURRENT_TIMESTAMP)", (digest,)
                    )
                    old.executescript(Path("tests/fixtures/sales_v130.sql").read_text(encoding="utf-8"))
                    old.commit()
                for _ in range(2):
                    exercise(sys.argv[1], legacy.parent, "legacy", False)
                assert len(list((legacy / "upgrade-backups").glob("pre-upgrade-*.db"))) == 1
                print("Legacy shop migration, login, stock, payment and restart verified")
