import sqlite3
import sys
from contextlib import closing

import pytest

import main


def test_wal_copy_retries_and_preserves_destination(tmp_path, monkeypatch):
    dest = tmp_path / "profile"
    monkeypatch.setattr(main.Config, "DATA_DIR", dest)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "cbpos.exe"))
    monkeypatch.setattr(main, "_early_log", [])
    (tmp_path / ".encryption_key").write_bytes(b"fixture")
    with closing(sqlite3.connect(tmp_path / "cbpos.db")) as source:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE records(id INTEGER)")
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        source.execute("INSERT INTO records VALUES (123)")
        source.commit()
        with monkeypatch.context() as patch:

            def fail(*args):
                raise OSError("copy interrupted")

            patch.setattr(main.shutil, "copy2", fail)
            with pytest.raises(OSError, match="copy interrupted"):
                main.ensure_data_dir()
        assert not (dest / "cbpos.db").exists()
        main.ensure_data_dir()
        assert (dest / ".encryption_key").read_bytes() == b"fixture"
        with closing(sqlite3.connect(dest / "cbpos.db")) as target:
            assert target.execute("SELECT * FROM records").fetchall() == [(123,)]
            target.execute("INSERT INTO records VALUES (456)")
            target.commit()
        main.ensure_data_dir()
        with closing(sqlite3.connect(dest / "cbpos.db")) as target:
            assert target.execute("SELECT * FROM records").fetchall() == [(123,), (456,)]
        assert source.execute("SELECT * FROM records").fetchall() == [(123,)]
