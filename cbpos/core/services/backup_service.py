"""
Backup and restore service for CB-POS data safety.

Provides AES-256 encrypted zip backups of the SQLite database,
product images, settings and data-folder assets (receipt logo).
Supports restore with safety snapshot, backup listing, retention
cleanup, and verification.
"""

import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Lock

import pyzipper

from cbpos.config import Config
from cbpos.core.utils.formatters import format_bytes

logger = logging.getLogger(__name__)

# Alembic shares its context across threads, even for separate staged databases.
_MIGRATION_LOCK = Lock()

# Cache only successful status checks, never plaintext passwords or restore decisions.
_STATUS_KEY = os.urandom(32)
_VERIFIED = deque(maxlen=32)

# AES-256 encryption for backup archives
_ZIP_ENCRYPTION = pyzipper.WZ_AES

# Data-folder assets (receipt logo, see receipt_logo_service) backed up under this name
_ASSETS_DIR = "assets"
_RECEIPT_LOGO_STEM = "receipt_logo"

# Expected files inside a valid backup
_REQUIRED_BACKUP_CONTENTS = {"cbpos.db"}

# Backup kinds and their (filename prefix, extension). Snapshots keep the
# historical "cbpos_backup_*.pre_restore.zip" name so existing ones are
# still recognised.
KIND_MANUAL = "manual"
KIND_AUTO = "auto"
KIND_SNAPSHOT = "snapshot"
_NAME_PATTERNS = {
    KIND_MANUAL: ("cbpos_backup_", ".zip"),
    KIND_AUTO: ("cbpos_auto_", ".zip"),
    KIND_SNAPSHOT: ("cbpos_backup_", ".pre_restore.zip"),
}
_TIMESTAMP_RE = re.compile(r"(\d{8}_\d{6})")

# Tables every CB POS database has; a cbpos.db without them came from
# something else and must never replace the shop's data.
_EXPECTED_TABLES = {"users", "products", "documents", "sales"}


class BackupError(ValueError):
    """A backup can't be used, with a stable ``code`` the UI can translate.

    Codes: ``no_password``, ``not_a_backup``, ``wrong_password``,
    ``db_invalid``, ``snapshot_failed``, ``db_in_use``, ``newer_version``,
    ``network_mode``, ``migration_failed``, ``rollback_failed``.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        """Store the code; ``detail`` is for logs only."""
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


class BackupService:
    """Creates and restores AES-encrypted zip backups of the SQLite database and product images."""

    @staticmethod
    def is_supported() -> bool:
        """Return True if backup/restore operations are supported (standalone SQLite mode)."""
        from cbpos.core.services.config_service import ConfigService

        return ConfigService.get("db_mode") != "network"

    @staticmethod
    def network_host() -> str:
        """Return the host address of the network database server."""
        from cbpos.core.services.config_service import ConfigService

        return ConfigService.get("network_db_host") or "localhost"

    @staticmethod
    def _require_standalone() -> None:
        """Raise BackupError if running in network mode."""
        if not BackupService.is_supported():
            raise BackupError("network_mode", "Backup and restore are not supported in network database mode")

    @staticmethod
    def create_backup(destination_dir: str, password: str | None, kind: str = KIND_MANUAL) -> str:
        """
        Create an AES-encrypted zip backup of the database, images, and settings.

        Args:
            destination_dir: Directory where backup zip will be saved.
            password: Encryption password (normally the shop backup password).
                Required -- a backup nobody knows the password to is useless.
            kind: KIND_MANUAL, KIND_AUTO or KIND_SNAPSHOT; decides the
                filename, and so which retention bucket the file falls into.

        Returns:
            Path of the backup file.

        Raises:
            ValueError: If no password is given or ``kind`` is unknown.
            FileNotFoundError: If database file doesn't exist.
            OSError: If backup directory can't be created.
        """
        BackupService._require_standalone()

        if not password:
            raise ValueError("A backup password is required")
        if kind not in _NAME_PATTERNS:
            raise ValueError(f"Unknown backup kind: {kind}")

        db_file = Config.DATA_DIR / "cbpos.db"
        images_dir = Config.DATA_DIR / "product_images"

        if not db_file.exists():
            raise FileNotFoundError(f"Database file not found: {db_file}")

        dest = Path(destination_dir)
        dest.mkdir(parents=True, exist_ok=True)

        prefix, ext = _NAME_PATTERNS[kind]
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = dest / f"{prefix}{timestamp}{ext}"

        # AESZipFile opens in "w" mode below, which truncates/overwrites
        # silently -- a second backup within the same second (e.g. a
        # scheduled backup firing right as someone clicks "Backup Now")
        # would otherwise destroy the first one with no warning.
        suffix = 1
        while backup_path.exists():
            backup_path = dest / f"{prefix}{timestamp}_{suffix}{ext}"
            suffix += 1

        password_bytes = password.encode("utf-8")

        try:
            with (
                tempfile.TemporaryDirectory() as tmp_dir,
                pyzipper.AESZipFile(
                    backup_path, "w", compression=pyzipper.ZIP_DEFLATED, encryption=_ZIP_ENCRYPTION
                ) as zf,
            ):
                zf.setpassword(password_bytes)

                # Add database -- a consistent copy, never the live file (#629)
                db_copy = Path(tmp_dir) / "cbpos.db"
                BackupService._copy_database(db_file, db_copy)
                zf.write(db_copy, "cbpos.db")
                logger.info("Added database to backup: %s", db_file)

                # Add product images (if directory exists)
                if images_dir.exists():
                    for img_file in images_dir.rglob("*"):
                        if img_file.is_file():
                            arcname = f"products/{img_file.relative_to(images_dir)}"
                            zf.write(img_file, arcname)

                # Add settings.json
                settings_file = Config.DATA_DIR / "settings.json"
                if settings_file.exists():
                    zf.write(settings_file, "settings.json")

                # Add data-folder assets such as the receipt logo (#626)
                assets_dir = Config.DATA_DIR / _ASSETS_DIR
                if assets_dir.exists():
                    for asset in assets_dir.rglob("*"):
                        if asset.is_file():
                            zf.write(asset, f"{_ASSETS_DIR}/{asset.relative_to(assets_dir).as_posix()}")
        except BaseException:
            # Never leave a half-written archive that looks like a backup
            backup_path.unlink(missing_ok=True)
            raise

        logger.info("Encrypted backup created: %s", backup_path)
        return str(backup_path)

    @staticmethod
    def _copy_database(db_file: Path, dest: Path) -> None:
        """Copy the live database with SQLite's online backup API.

        Zipping the live file could catch it mid-write, and misses
        committed data still in the WAL. The backup API gives a
        consistent snapshot while the app keeps selling. The copy is
        switched to a plain rollback journal so it is one self-contained
        file.
        """
        src = sqlite3.connect(str(db_file), timeout=30)
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
                dst.execute("PRAGMA journal_mode=DELETE")
            finally:
                dst.close()
        finally:
            src.close()

    @staticmethod
    def run_auto_backup(backup_dir: str, keep_count: int, *, defer_cleanup: bool = False) -> str | None:
        """
        Make the automatic (on close) backup with the shop backup password.

        Auto-backups get their own ``cbpos_auto_*`` name and retention, so
        they can never push manual backups or safety snapshots out.

        Args:
            backup_dir: Directory for the backup.
            keep_count: How many auto-backups to keep.
            defer_cleanup: At exit only use cached verification and queue a next-run check.

        Returns:
            The backup path, or None if skipped because no shop backup
            password is set -- an archive nobody can open looks like a
            backup but can't be restored, which is worse than none.
        """
        BackupService._require_standalone()

        from cbpos.core.services.config_service import ConfigService

        password = ConfigService.get_backup_password()
        if not password:
            logger.warning("Auto-backup skipped: no shop backup password set")
            return None
        path = BackupService.create_backup(backup_dir, password, kind=KIND_AUTO)
        BackupService.cleanup_old_backups(backup_dir, keep_count, kinds=(KIND_AUTO,), cached_only=defer_cleanup)
        return path

    @staticmethod
    def resume_auto_cleanup(backup_dir: str, keep_count: int) -> int:
        """Complete automatic retention deferred after a successful backup on exit."""
        pending = Path(backup_dir) / ".cbpos-auto-cleanup"
        if not pending.is_file():
            return 0
        deleted = BackupService.cleanup_old_backups(backup_dir, keep_count, kinds=(KIND_AUTO,))
        pending.unlink(missing_ok=True)
        return deleted

    @staticmethod
    def restore_backup(backup_path: str, password: str, snapshot_dir: str = None) -> bool:
        """
        Restore a backup by extracting and replacing the current database and assets.

        Nothing is replaced until the archive has been extracted and its
        database passed ``PRAGMA integrity_check`` and has the CB POS
        tables, and a safety snapshot of the current data -- locked with
        the shop backup password, so it can itself be restored -- has been
        written. If any of that fails the restore is aborted (#628).

        Args:
            backup_path: Path to the encrypted backup zip file.
            password: Decryption password.
            snapshot_dir: Directory for the pre-restore safety snapshot.
                Defaults to the same configured backup directory every UI
                call site already resolves (``ConfigService`` override, or
                :meth:`get_default_backup_dir`). Callers should not normally
                need to pass this explicitly -- it exists mainly so tests
                can pin the snapshot to a temp directory instead of it
                silently falling back to the real default.

        Returns:
            True if restore succeeded.

        Raises:
            FileNotFoundError: If backup file doesn't exist.
            BackupError: If the archive isn't a usable CB POS backup, the
                password is wrong, no shop backup password is set, the
                safety snapshot can't be written, or the database is in use.
                A rollback_failed code requires manual recovery before trading.
        """
        BackupService._require_standalone()

        from cbpos.core.services.config_service import ConfigService

        backup_file = Path(backup_path)
        if not backup_file.exists():
            raise FileNotFoundError(f"Backup file not found: {backup_path}")

        db_file = Config.DATA_DIR / "cbpos.db"

        # Extract to temp directory first and validate before touching anything
        with tempfile.TemporaryDirectory(dir=Config.DATA_DIR, ignore_cleanup_errors=True) as tmp_dir:
            tmp_path = Path(tmp_dir) / "archive"
            BackupService._open_archive(backup_file, password, extract_to=tmp_path)
            extracted_db = tmp_path / "cbpos.db"
            BackupService._validate_database(extracted_db)
            BackupService._validate_settings(tmp_path / "settings.json")

            from cbpos.infrastructure import sync_server

            # Block new sync traffic and drain in-flight requests before the
            # pre-restore safety snapshot so no accepted sale is lost across
            # the snapshot-to-swap window (#1115 / T02).
            try:
                restore_window = sync_server.exclusive_restore_window()
                gate = restore_window.__enter__()
            except TimeoutError as e:
                raise BackupError("db_in_use", str(e)) from e

            try:
                # Safety snapshot of the current data -- no snapshot, no restore
                if db_file.exists():
                    snapshot_password = ConfigService.get_backup_password()
                    if not snapshot_password:
                        raise BackupError("no_password", "a shop backup password is needed for the safety snapshot")
                    if snapshot_dir is None:
                        snapshot_dir = ConfigService.get("backup_dir") or BackupService.get_default_backup_dir()
                    try:
                        Path(snapshot_dir).mkdir(parents=True, exist_ok=True)
                        snapshot_path = BackupService.create_backup(
                            str(snapshot_dir), snapshot_password, kind=KIND_SNAPSHOT
                        )
                        if not BackupService.verify_backup(snapshot_path, snapshot_password)["valid"]:
                            raise ValueError("Safety snapshot failed verification")
                    except Exception as e:
                        raise BackupError("snapshot_failed", str(e)) from e
                    logger.info("Pre-restore snapshot saved: %s", snapshot_path)

                from cbpos.core.database import Database

                BackupService._prepare_database(extracted_db)
                try:
                    Database().engine.dispose()
                except Exception as e:
                    raise BackupError("db_in_use", str(e)) from e
                try:
                    BackupService._publish_restore(tmp_path, db_file)
                except BackupError as e:
                    if e.code == "rollback_failed":
                        gate.keep_closed()
                    raise
                gate.keep_closed()
            finally:
                restore_window.__exit__(None, None, None)

        logger.info("Backup restored successfully from: %s", backup_path)
        return True

    @staticmethod
    def _prepare_database(extracted_db: Path) -> None:
        """Exercise the entire migration and identity change on a disposable copy."""
        # Keep migration side effects (including upgrade markers) off the live store.
        from sqlalchemy import URL

        from cbpos.core.services.local_identity_service import LocalIdentityService
        from cbpos.core.services.schema_migration_service import SchemaMigrationService

        db_uri = URL.create("sqlite", database=str(extracted_db))
        try:
            with _MIGRATION_LOCK:
                SchemaMigrationService.migrate_to_head(db_uri)
            LocalIdentityService.regenerate(db_uri=db_uri)
            BackupService._validate_database(extracted_db)
        except Exception as e:
            raise BackupError("migration_failed", str(e)) from e

    @staticmethod
    def _validate_settings(settings: Path) -> None:
        """Reject malformed settings before normal loading could quarantine the live file."""
        if settings.exists():
            try:
                from cbpos.core.services.config_service import ConfigService

                candidate = json.loads(settings.read_text(encoding="utf-8"))
                if not isinstance(candidate, dict):
                    raise ValueError("settings must be an object")
                ConfigService.migrate_settings(candidate)
            except (OSError, ValueError, AttributeError, TypeError) as e:
                raise BackupError("corrupt", str(e)) from e

    @staticmethod
    def _publish_restore(archive: Path, db_file: Path) -> None:
        """Journal affected files and commit by replacing the database last."""
        from cbpos.core.services.config_service import ConfigService

        root = db_file.parent
        changes: dict[Path, Path | None] = {}
        assets = archive / _ASSETS_DIR
        if any(p.is_file() for p in assets.glob(f"{_RECEIPT_LOGO_STEM}.*")):
            for old in (root / _ASSETS_DIR).glob(f"{_RECEIPT_LOGO_STEM}.*"):
                changes[old] = None
        for source, destination in ((archive / "products", root / "product_images"), (assets, root / _ASSETS_DIR)):
            for item in source.rglob("*"):
                if item.is_file():
                    changes[destination / item.relative_to(source)] = item
        settings = archive / "settings.json"
        if settings.exists():
            changes[root / settings.name] = settings

        originals = archive.parent / "originals"
        originals.mkdir()
        undo: list[tuple[Path, Path | None]] = []
        try:
            for dest, staged in changes.items():
                if dest.is_symlink() or not dest.resolve().is_relative_to(root.resolve()):
                    raise BackupError("corrupt", "unsafe restore destination")
                previous = None
                if dest.exists():
                    previous = originals / str(len(undo))
                    shutil.copy2(dest, previous)
                if staged is None:
                    dest.unlink()
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(staged, dest)
                undo.append((dest, previous))
            with ConfigService.restoring_settings(reload_settings=root / settings.name in changes):
                BackupService._replace_database(archive / "cbpos.db", db_file)
        except BaseException as failure:
            failed = False
            for dest, previous in reversed(undo):
                try:
                    if previous is None:
                        dest.unlink(missing_ok=True)
                    else:
                        os.replace(previous, dest)
                except OSError:
                    failed = True
                    logger.exception("Could not roll back %s", dest)
            if failed:
                ConfigService.freeze_writes()
                raise BackupError("rollback_failed") from failure
            raise

    @staticmethod
    def _open_archive(
        backup_file: Path, password: str, extract_to: Path | None = None, members: list[str] | None = None
    ) -> list[str]:
        """Open a backup archive, check it has cbpos.db and its members read back.

        Args:
            backup_file: The archive.
            password: Its password.
            extract_to: If given, extract there (which also checks what is
                extracted); otherwise only test every member.
            members: With ``extract_to``, extract only these (default all).

        Returns:
            The archive's member names.

        Raises:
            BackupError: ``not_a_backup``, ``wrong_password`` or ``corrupt``.
        """
        opened = False
        try:
            with pyzipper.AESZipFile(backup_file, "r") as zf:
                opened = True
                zf.setpassword(password.encode("utf-8"))
                names = zf.namelist()
                if not _REQUIRED_BACKUP_CONTENTS.issubset(names):
                    raise BackupError("not_a_backup", "no cbpos.db in archive")
                if extract_to is not None:
                    zf.extractall(extract_to, members=members)
                else:
                    bad_file = zf.testzip()
                    if bad_file is not None:
                        raise BackupError("corrupt", f"bad member {bad_file}")
                return names
        except BackupError:
            raise
        except RuntimeError as e:
            # pyzipper reports a wrong password as RuntimeError
            raise BackupError("wrong_password", str(e)) from e
        except (pyzipper.BadZipFile, zipfile.BadZipFile, OSError, EOFError, ValueError) as e:
            # Failing to even open it: not a zip at all. Failing while
            # reading members: a damaged archive.
            raise BackupError("corrupt" if opened else "not_a_backup", str(e)) from e

    @staticmethod
    def _validate_database(db_path: Path) -> None:
        """Check an extracted database is healthy and really a CB POS database.

        Raises:
            BackupError: ``db_invalid`` (not SQLite, or integrity_check
                fails) or ``not_a_backup`` (missing CB POS tables).
        """
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                rows = conn.execute("PRAGMA integrity_check").fetchall()
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                revisions = []
                if "alembic_version" in tables:
                    revisions = [r[0] for r in conn.execute("SELECT version_num FROM alembic_version").fetchall()]
            finally:
                conn.close()
        except sqlite3.DatabaseError as e:
            raise BackupError("db_invalid", str(e)) from e
        if rows != [("ok",)]:
            raise BackupError("db_invalid", "; ".join(str(r[0]) for r in rows[:5]))
        missing = _EXPECTED_TABLES - tables
        if missing:
            raise BackupError("not_a_backup", f"missing tables: {sorted(missing)}")
        if revisions:
            from cbpos.core.services.schema_migration_service import SchemaMigrationService

            known = SchemaMigrationService.known_revisions()
            for rev in revisions:
                if rev not in known:
                    raise BackupError("newer_version", rev)

    @staticmethod
    def _replace_database(new_db: Path, db_file: Path) -> None:
        """Swap ``new_db`` in as ``db_file`` without leaving a stale WAL behind.

        The live database runs in WAL mode. A leftover ``-wal`` file next to
        the new database would be replayed onto it and corrupt it, but it
        may also hold committed data, so it is checkpointed (never just
        deleted). If it can't be cleared, something still has the database
        open and the restore is aborted with nothing changed.

        Raises:
            BackupError: ``db_in_use``.
        """
        wal = db_file.with_name(db_file.name + "-wal")
        shm = db_file.with_name(db_file.name + "-shm")
        if wal.exists():
            try:
                conn = sqlite3.connect(str(db_file))
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                finally:
                    conn.close()
            except sqlite3.Error as e:
                raise BackupError("db_in_use", str(e)) from e
            if wal.exists():
                raise BackupError("db_in_use", "write-ahead log still in use")
        for side in (wal, shm):
            try:
                side.unlink(missing_ok=True)
            except OSError as e:
                raise BackupError("db_in_use", str(e)) from e

        try:
            # Staging is on the live volume, so the final operation is atomic.
            os.replace(new_db, db_file)
        except OSError as e:
            raise BackupError("db_in_use", str(e)) from e

    @staticmethod
    def backup_kind(filename: str) -> str | None:
        """Return the backup kind (manual/auto/snapshot) for a filename, or None if it isn't one."""
        if not filename.endswith(".zip"):
            return None
        if filename.startswith("cbpos_auto_"):
            return KIND_AUTO
        if filename.startswith("cbpos_backup_"):
            return KIND_SNAPSHOT if ".pre_restore" in filename else KIND_MANUAL
        return None

    @staticmethod
    def _backup_files(backup_path: Path) -> list[Path]:
        """Return every backup archive, of any kind, in a directory."""
        return [f for f in backup_path.glob("cbpos_*.zip") if f.is_file() and BackupService.backup_kind(f.name)]

    @staticmethod
    def list_backups(backup_dir: str) -> list[dict[str, object]]:
        """
        List available backup files in a directory, sorted newest first.

        Args:
            backup_dir: Directory to scan for backup files.

        Returns:
            List of dicts with keys: path, filename, date, size, type
            ("manual", "auto" or "snapshot") and is_pre_restore.
        """
        backups: list[dict[str, object]] = []
        backup_path = Path(backup_dir)

        if not backup_path.exists():
            return backups

        for f in BackupService._backup_files(backup_path):
            stat = f.stat()
            kind = BackupService.backup_kind(f.name)
            # Date from the filename's YYYYMMDD_HHMMSS, else the file time
            match = _TIMESTAMP_RE.search(f.name)
            try:
                date_obj = datetime.strptime(match.group(1), "%Y%m%d_%H%M%S") if match else None
            except ValueError:
                date_obj = None
            if date_obj is None:
                date_obj = datetime.fromtimestamp(stat.st_mtime)
            date_str = date_obj.strftime("%Y-%m-%d %H:%M:%S")

            backups.append(
                {
                    "path": str(f),
                    "filename": f.name,
                    "date": date_str,
                    "size": format_bytes(stat.st_size),
                    "original_size": BackupService._original_size(f),
                    "type": kind,
                    "is_pre_restore": kind == KIND_SNAPSHOT,
                }
            )

        # Sort newest first
        backups.sort(key=lambda x: (x["date"], x["filename"]), reverse=True)
        return backups

    @staticmethod
    def _original_size(backup_file: Path) -> str | None:
        """Uncompressed size of an archive's contents ("compressed from ..."), or None if unreadable.

        Read from the zip directory, which isn't encrypted, so no password is needed.
        """
        try:
            with pyzipper.AESZipFile(backup_file, "r") as zf:
                return format_bytes(sum(info.file_size for info in zf.infolist()))
        except Exception:
            return None

    @staticmethod
    def last_backup_status(backups: list[dict[str, object]], password: str | None) -> dict[str, object]:
        """
        Report the newest manual/auto backup and whether it passes deep verification.

        Args:
            backups: Output of :meth:`list_backups` (newest first).
            password: The shop backup password, or None if none is set.

        Returns:
            Dict with ``date`` (str or None) and ``restorable`` (bool).
        """
        newest = next((b for b in backups if b.get("type") in (KIND_MANUAL, KIND_AUTO)), None)
        if newest is None:
            return {"date": None, "restorable": False}
        restorable = BackupService._verified(Path(str(newest["path"])), password)
        return {"date": newest["date"], "restorable": restorable}

    @staticmethod
    def _verified(path: Path, password: str | None, *, cached_only: bool = False) -> bool:
        """Reuse a deep check only for an unchanged archive and the same credentials."""
        if not password or not BackupService.is_supported():
            return False

        def identity():
            stat = path.stat()
            return (
                path.resolve(),
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
                hmac.digest(_STATUS_KEY, password.encode(), "sha256"),
            )

        try:
            key = identity()
            if key in _VERIFIED:
                return True
            if cached_only:
                return False
            if BackupService.verify_backup(str(path), password)["valid"] and key == identity():
                _VERIFIED.append(key)
                return True
        except OSError:
            logger.warning("Cannot verify backup %s", path, exc_info=True)
        return False

    @staticmethod
    def cleanup_old_backups(
        backup_dir: str,
        keep_count: int = 5,
        kinds: tuple[str, ...] = (KIND_MANUAL, KIND_AUTO, KIND_SNAPSHOT),
        *,
        cached_only: bool = False,
    ) -> int:
        """
        Delete oldest backups beyond the retention limit.

        Each kind (manual, auto, pre-restore snapshot) is retained
        separately, keeping up to ``keep_count`` most recent files, so one
        kind can never push another out. Pre-restore snapshots used to be
        excluded from cleanup entirely, so they piled up forever (#341);
        auto-backups used to share the manual bucket and delete them (#619).

        Args:
            backup_dir: Directory containing backup files.
            keep_count: Number of most recent backups to keep, per kind.
            kinds: Which kinds to clean up (auto-backup on close only
                cleans its own).
            cached_only: Do not run a new deep verification during shutdown.

        Returns:
            Number of backups deleted.
        """
        backup_path = Path(backup_dir)
        if not backup_path.exists():
            return 0

        from cbpos.core.services.config_service import ConfigService

        password = ConfigService.get_backup_password()
        if not password or keep_count < 1:
            return 0
        all_backups = BackupService._backup_files(backup_path)
        to_delete: list[Path] = []
        for kind in kinds:
            of_kind = sorted(
                (f for f in all_backups if BackupService.backup_kind(f.name) == kind),
                key=lambda f: f.stat().st_mtime,
                reverse=True,
            )
            # A damaged new archive must never displace the last usable one.
            if len(of_kind) <= keep_count:
                continue
            if any(BackupService._verified(f, password, cached_only=cached_only) for f in of_kind[:keep_count]):
                to_delete.extend(of_kind[keep_count:])
            elif cached_only and kind == KIND_AUTO:
                # Only a successful auto-backup can queue next-session retention.
                (backup_path / ".cbpos-auto-cleanup").touch()

        deleted = 0
        for old_backup in to_delete:
            try:
                old_backup.unlink()
                logger.info("Deleted old backup: %s", old_backup)
                deleted += 1
            except OSError as e:
                logger.warning("Could not delete old backup %s: %s", old_backup, e)

        return deleted

    @staticmethod
    def delete_backup(backup_path: str) -> bool:
        """
        Permanently delete a single backup file.

        Args:
            backup_path: Full path to the backup file to delete.

        Returns:
            True if the file was deleted, False if it didn't exist or
            couldn't be removed.
        """
        path = Path(backup_path)
        if not path.exists():
            return False
        try:
            path.unlink()
            logger.info("Deleted backup: %s", path)
            return True
        except OSError as e:
            logger.warning("Could not delete backup %s: %s", path, e)
            return False

    @staticmethod
    def verify_backup(backup_path: str, password: str, deep: bool = True) -> dict[str, object]:
        """
        Verify a backup file without restoring it.

        Args:
            backup_path: Path to the backup zip file.
            password: Decryption password.
            deep: Also extract cbpos.db to a temp folder and run the same
                database checks a restore does (integrity_check, CB POS
                tables, migration and identity refresh). False only checks readability.

        Returns:
            Dict with keys: valid (bool), files (list), size (str),
            error (str or None) and error_code (BackupError code or None).
        """
        result: dict[str, object] = {
            "valid": False,
            "files": [],
            "size": "0 KB",
            "error": None,
            "error_code": None,
        }

        backup_file = Path(backup_path)
        if not backup_file.exists():
            result["error"] = "File not found"
            result["error_code"] = "not_found"
            return result

        result["size"] = format_bytes(backup_file.stat().st_size)

        try:
            if deep:
                BackupService._require_standalone()
                with tempfile.TemporaryDirectory() as tmp_dir:
                    extracted = Path(tmp_dir)
                    result["files"] = BackupService._open_archive(backup_file, password, extracted)
                    BackupService._validate_database(extracted / "cbpos.db")
                    BackupService._validate_settings(extracted / "settings.json")
                    BackupService._prepare_database(extracted / "cbpos.db")
            else:
                result["files"] = BackupService._open_archive(backup_file, password)
            result["valid"] = True
        except BackupError as e:
            result["error"] = str(e)
            result["error_code"] = e.code

        return result

    @staticmethod
    def get_default_backup_dir() -> str:
        """Return default backup directory (user's Documents/CB-POS-Backups)."""
        return str(Path.home() / "Documents" / "CB-POS-Backups")
