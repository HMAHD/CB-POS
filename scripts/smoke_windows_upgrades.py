"""Run the installed migration entry point against isolated historical profiles."""

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic.script import ScriptDirectory
from sqlalchemy import URL, create_engine

from tests.fixtures.models_v122 import Base as LegacyBase


def check_upgrade(executable, kind):
    with TemporaryDirectory(prefix="CB POS 20% café ") as temp:
        root = Path(temp)
        db = root / "CB POS" / "cbpos.db"
        db.parent.mkdir()
        if kind == "1.2.2":
            engine = create_engine(URL.create("sqlite", database=str(db)))
            LegacyBase.metadata.create_all(engine)
            engine.dispose()
        with closing(sqlite3.connect(db)) as conn:
            if kind == "1.3.0":
                conn.executescript(Path("tests/fixtures/schema_v130.sql").read_text(encoding="utf-8"))
                conn.execute("INSERT INTO roles VALUES (42, 'Shop', 5, CURRENT_TIMESTAMP)")
                conn.execute("INSERT INTO users VALUES (7, 'owner', 'fixture', 42, 1, 0, NULL, CURRENT_TIMESTAMP)")
            elif kind == "unknown":
                conn.execute("CREATE TABLE unrelated (id INTEGER)")
            elif kind == "newer":
                conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)")
                conn.execute("INSERT INTO alembic_version VALUES ('future')")
            conn.commit()
        original = db.read_bytes()
        env = dict(os.environ, LOCALAPPDATA=str(root))
        env.pop("PYTHONPATH", None)
        for _ in range(2):
            result = subprocess.run([executable, "--migrate-only"], env=env, cwd=root, timeout=90, check=False)
            if kind in ("unknown", "newer"):
                assert result.returncode == 1 and original == db.read_bytes(), kind
                continue
            assert result.returncode == 0, kind
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
                    ScriptDirectory("alembic").get_current_head(),
                )
                assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                assert not conn.execute("PRAGMA foreign_key_check").fetchall()
                if kind == "1.3.0":
                    assert conn.execute("SELECT username,pin_hash,role_id FROM users WHERE id=7").fetchone() == (
                        "owner",
                        "fixture",
                        42,
                    )
        print("Installed migration checks passed", kind)


if __name__ == "__main__":
    for fixture in ("1.2.2", "1.3.0", "unknown", "newer"):
        check_upgrade(str(Path(sys.argv[1]).resolve()), fixture)
