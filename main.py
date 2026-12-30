import logging
import logging.handlers
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from PyQt6.QtCore import Qt, QtMsgType, qInstallMessageHandler
from PyQt6.QtGui import QFont, QGuiApplication
from PyQt6.QtWidgets import QApplication

from cbpos.config import Config
from cbpos.infrastructure.resource_loader import ResourceLoader

# MainWindow pulls in most of the app (pandas, reportlab, ...), so it is imported
# inside main() after the splash is up (#691), in stages so the splash can say
# which part is loading (#722). The two heavy dependencies go first, then the
# rest of the screens. Measured with ``python -X importtime``.
_MAIN_WINDOW_IMPORT_STAGES: tuple[tuple[str, str], ...] = (
    ("startup.loading_printing", "cbpos.core.services.printer_service"),  # python-escpos
    ("startup.loading_pdf", "cbpos.core.services.export_service"),  # xhtml2pdf
    ("startup.loading_screens", "cbpos.ui.main_window"),
)

# Buffer for early messages emitted before the logging system is ready.
# Flushed to the logger by ``_flush_early_log()`` after ``setup_logging()``.
_early_log: list[str] = []

# Startup splash (#691); closed once the first real window shows.
_splash = None


def _is_imported(module: str) -> bool:
    """Whether *module* is already loaded (seam for tests)."""
    return module in sys.modules


def _load_main_window_class(status: Callable[[str], None]) -> type:
    """Import MainWindow stage by stage, announcing each stage that really loads.

    A stage already imported by an earlier step is skipped silently, so the
    splash never names work that isn't happening.

    Args:
        status: Called with a ``startup.*`` i18n key before each stage.

    Returns:
        type: The MainWindow class.
    """

    def announce(index: int) -> None:
        key, module = _MAIN_WINDOW_IMPORT_STAGES[index]
        if not _is_imported(module):
            status(key)

    # Keep these imports explicit so PyInstaller follows the full UI graph.
    announce(0)
    import cbpos.core.services.printer_service

    announce(1)
    import cbpos.core.services.export_service  # noqa: F401

    announce(2)
    from cbpos.ui.main_window import MainWindow

    return MainWindow


def _close_splash() -> None:
    """Hide the startup splash so it never covers a dialog."""
    global _splash
    if _splash is not None:
        _splash.close()
        _splash = None


def _flush_early_log() -> None:
    """Write buffered early messages to the application logger."""
    _logger = logging.getLogger("cbpos.bootstrap")
    for msg in _early_log:
        _logger.warning(msg)
    _early_log.clear()


def _report_crash(exc_type, exc_value, exc_traceback) -> None:
    """Log an uncaught exception and show a crash dialog if possible.

    Installed as ``sys.excepthook`` so a crash on the packaged Windows
    build (built with ``console=False`` in cbpos.spec) is never silently
    swallowed -- printing to stdout alone writes to a console that doesn't
    exist there. Also used as the fallback for exceptions raised before
    ``sys.excepthook`` is installed (e.g. during ``ensure_data_dir()``).
    """
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return

    try:
        logging.getLogger("cbpos.crash").critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback))
    except Exception:
        # Logging isn't configured yet (crash happened before setup_logging()) --
        # fall back to stderr, which at least helps when running from a console.
        import traceback

        traceback.print_exception(exc_type, exc_value, exc_traceback)

    app = QApplication.instance()
    if app is not None:
        from PyQt6.QtWidgets import QMessageBox

        _close_splash()

        log_path = "logs"
        try:
            from cbpos.config import Config

            log_path = str(Config.DATA_DIR / "logs")
        except Exception:
            pass

        # Use translated crash strings when i18n is available, but fall back to
        # English literals so an early crash before i18n initialization never crashes
        # the unhandled exception handler itself (#807).
        try:
            from cbpos.i18n import _t

            title = _t("crash.title")
            body = _t("crash.body", path=log_path)
        except Exception:
            title = "CB POS"
            body = (
                f"CB POS ran into a problem and needs to close. Your sales are saved. "
                f"Please open CB POS again. If this keeps happening, send the log file "
                f"from {log_path} to support."
            )

        QMessageBox.critical(
            None,
            title,
            body,
        )


def run_migrations(status: Callable[[str], None] | None = None, *, retry: bool = False) -> str | None:
    """Apply pending Alembic migrations to bring the database schema up to date.

    Delegates to ``SchemaMigrationService``, preserving the return contract
    (None on success, error message or code on failure).
    """
    from cbpos.config import Config
    from cbpos.core.services.config_service import ConfigService
    from cbpos.core.services.schema_migration_service import (
        MigrationError,
        SchemaMigrationService,
    )

    if ConfigService.get("db_mode") == "network":
        return None  # NetworkSchemaGate handles the active PostgreSQL store.

    db_path = Config.DATA_DIR / "cbpos.db"
    if SchemaMigrationService.upgrade_marker(db_path).exists() and (not retry or not db_path.exists()):
        return "upgrade_interrupted"
    if not db_path.exists():
        return None  # No database yet — will be created by DatabaseSetupService

    if status is not None:
        status("startup.checking_data")

    try:
        SchemaMigrationService.migrate_to_head(Config.DB_URI, status=status, retry=retry)
        logging.getLogger("cbpos.bootstrap").info("Database schema check / migration completed.")
    except MigrationError as e:
        _early_log.append(f"ERROR: Auto-migration failed: {e}")
        return e.code
    except Exception as e:
        _early_log.append(f"ERROR: Auto-migration failed: {e}")
        return str(e)
    return None


def _recover_upgrade(error: str) -> bool:
    """Offer recovery before opening any setup or login window."""
    from PyQt6.QtCore import QUrl
    from PyQt6.QtGui import QDesktopServices
    from PyQt6.QtWidgets import QMessageBox

    from cbpos.core.services.schema_migration_service import SchemaMigrationService
    from cbpos.i18n import _t

    path = Config.DATA_DIR / "cbpos.db"
    title = _t("main_window.migration_failed_title")
    while error:
        if error in ("newer_version", "unknown_schema") and not SchemaMigrationService.upgrade_marker(path).exists():
            QMessageBox.critical(None, title, _t(f"startup.migration_{error}"))
            return False
        box = QMessageBox(QMessageBox.Icon.Critical, title, _t("startup.upgrade_recovery"))
        retry = box.addButton(_t("common.retry"), QMessageBox.ButtonRole.AcceptRole)
        folder = box.addButton(_t("startup.open_backups"), QMessageBox.ButtonRole.ActionRole)
        restore = box.addButton(_t("startup.restore_upgrade"), QMessageBox.ButtonRole.DestructiveRole)
        restore.setEnabled(SchemaMigrationService.upgrade_marker(path).exists())
        box.addButton(_t("common.cancel"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is folder:
            backups = path.parent / "upgrade-backups"
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(backups if backups.is_dir() else path.parent)))
            continue
        if clicked is restore:
            if (
                QMessageBox.question(
                    None,
                    title,
                    _t("startup.confirm_upgrade_restore"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                continue
            try:
                SchemaMigrationService.restore_upgrade_snapshot(path)
            except Exception as exc:
                logging.getLogger("cbpos.bootstrap").error("Upgrade restore failed (%s)", type(exc).__name__)
                QMessageBox.critical(None, title, _t("startup.restore_upgrade_failed"))
                continue
        elif clicked is not retry:
            return False
        error = run_migrations(retry=True) or ""
        _flush_early_log()
    return True


def ensure_data_dir() -> None:
    """Create the user data directory and migrate legacy data if needed.

    On first launch after an update that moves data to AppData, this
    copies cbpos.db, settings.json, and .encryption_key from the old
    install-relative location to the new platform-specific DATA_DIR.
    """
    data_dir = Config.DATA_DIR
    data_dir.mkdir(parents=True, exist_ok=True)

    # Only migrate when running as an installed app (frozen) and the
    # new data dir does not yet have a database.
    if not getattr(sys, "frozen", False):
        return

    new_db = data_dir / "cbpos.db"
    if new_db.exists() or new_db.with_name("cbpos.db.upgrading").exists():
        return  # Already migrated or fresh install with DB created

    # Look for legacy data next to the executable (old install layout).
    exe_dir = Path(sys.executable).parent
    legacy_db = exe_dir / "cbpos.db"
    if not legacy_db.exists():
        return  # Truly fresh install, nothing to migrate

    import sqlite3
    from contextlib import closing
    from tempfile import TemporaryDirectory

    # A raw file copy misses committed WAL pages. Stage on the same volume,
    # publishing the DB last so interrupted migrations are retried on launch.
    with TemporaryDirectory(dir=data_dir, prefix=".migration-") as temp:
        stage = Path(temp)
        with (
            closing(sqlite3.connect(legacy_db.as_uri() + "?mode=ro", uri=True)) as source,
            closing(sqlite3.connect(stage / new_db.name)) as target,
        ):
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("Legacy database integrity check failed")

        for filename in ("settings.json", ".encryption_key"):
            src = exe_dir / filename
            dst = data_dir / filename
            if src.exists():
                if dst.exists() and src.read_bytes() != dst.read_bytes():
                    raise FileExistsError(f"Conflicting legacy file: {filename}")
                if not dst.exists():
                    shutil.copy2(src, stage / filename)

        legacy_images = exe_dir / "cbpos" / "assets" / "products"
        if legacy_images.exists() and not (data_dir / "product_images").exists():
            shutil.copytree(legacy_images, stage / "product_images")
        for name in ("settings.json", ".encryption_key", "product_images", new_db.name):
            if (stage / name).exists():
                (stage / name).rename(data_dir / name)


def setup_logging() -> None:
    """
    Configure file-based logging for the application.

    Writes WARNING+ messages to logs/cbpos.log with rotation
    (5 MB max, 3 backups). Console output remains unchanged.
    """
    log_dir = Config.DATA_DIR / "logs"
    log_dir.mkdir(exist_ok=True)

    file_handler = logging.handlers.RotatingFileHandler(
        log_dir / "cbpos.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(logging.WARNING)
    file_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"))

    root_logger = logging.getLogger()
    root_logger.addHandler(file_handler)
    # Ensure root logger level allows WARNING+ through
    if root_logger.level > logging.WARNING or root_logger.level == logging.NOTSET:
        root_logger.setLevel(logging.WARNING)


def qt_message_handler(mode: QtMsgType, context, message: str):
    """
    Custom Qt message handler to filter out internal Qt warnings.

    Suppresses:
    - "OpenType support missing" warnings (internal Qt rendering)
    - Script-related warnings (script 20, script 16, etc.)

    Allows all other messages through to help debug real errors.
    """
    # Suppress OpenType and script warnings (these are internal Qt noise)
    if "OpenType support missing" in message:
        return
    if "script 20" in message or "script 16" in message:
        return

    # Allow all other messages through
    if mode == QtMsgType.QtDebugMsg:
        print(f"[Qt Debug] {message}")
    elif mode == QtMsgType.QtWarningMsg:
        print(f"[Qt Warning] {message}")
    elif mode == QtMsgType.QtCriticalMsg:
        print(f"[Qt Critical] {message}")
    elif mode == QtMsgType.QtFatalMsg:
        print(f"[Qt Fatal] {message}")


def main():
    """
    Application entry point.

    Initializes Qt application, loads resources, and launches the main window.
    Font loading MUST happen before any UI is created to prevent fallback to
    system fonts.
    """
    if "--migrate-only" in sys.argv:  # CI smoke test of the frozen exe (#630): no GUI, no single-instance
        ensure_data_dir()
        sys.exit(1 if run_migrations() else 0)

    # Install custom message handler to suppress Qt internal warnings
    qInstallMessageHandler(qt_message_handler)

    # Ensure high DPI scaling and consistent fractional display scaling across platforms (#600)
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    # Own taskbar identity (must precede the first window) (#692)
    from cbpos.infrastructure.app_identity import apply_app_icon, set_windows_app_user_model_id

    set_windows_app_user_model_id()

    app = QApplication(sys.argv)
    app.setApplicationName("CB POS")
    app.setOrganizationName("Ceylon Byte")
    app.setOrganizationDomain("ceybyte.com")

    # One CB POS per user: a second launch brings the running one to the
    # front and exits here, before any slow startup work (#691).
    from cbpos.infrastructure import single_instance

    instance = single_instance.acquire()
    if instance is None:
        sys.exit(0)

    # Window icon every window and dialog inherits (#692)
    apply_app_icon(app)

    # Ensure user data directory exists and migrate legacy data if needed
    ensure_data_dir()

    # Create a named mutex so the Inno Setup installer can detect a running instance.
    # On non-Windows this is harmless — ctypes.windll doesn't exist.
    try:
        import ctypes

        ctypes.windll.kernel32.CreateMutexW(None, False, "CBPOSAppMutex")
    except (AttributeError, OSError):
        pass  # Not on Windows — skip

    # Set up file-based error logging
    setup_logging()
    _flush_early_log()
    try:
        from cbpos.core.services.printer_service import cleanup_print_spool

        cleanup_print_spool()
    except Exception as e:
        logging.getLogger("cbpos.bootstrap").warning("[BOOTSTRAP] Failed to clean up print spool: %s", e)

    # Route uncaught exceptions to the log + a crash dialog instead of a
    # stdout that doesn't exist on the packaged (console=False) build.
    sys.excepthook = _report_crash

    # CRITICAL: Load fonts BEFORE any UI is created
    print("[BOOTSTRAP] Loading application resources...")
    primary_font_family = ResourceLoader.load_fonts()

    # Force the application-wide default font with full script fallback
    default_font = QFont(primary_font_family, 10)
    default_font.setFamilies(ResourceLoader.get_font_families())
    app.setFont(default_font)
    print(f"[BOOTSTRAP] Application font set to: {primary_font_family} with fallbacks {default_font.families()}")

    # Set application language from saved config (the splash text needs it)
    from cbpos.core.services.config_service import ConfigService
    from cbpos.i18n import register_language_callback, set_language

    saved_language = ConfigService.get("language") or "en"
    set_language(saved_language)

    # Show loading feedback right away; the rest of startup can take seconds (#691).
    global _splash
    from cbpos.ui.startup_splash import create_startup_splash, set_startup_status

    _splash = create_startup_splash()
    _splash.show()
    app.processEvents()

    # Bring the right window forward when another launch asks us to (#691).
    _front: dict = {"window": None}

    def _activate_existing() -> None:
        target = _front["window"] or app.activeModalWidget()
        if target is None and _splash is not None and _splash.isVisible():
            target = _splash
        single_instance.bring_to_front(target)

    instance.activation_requested.connect(_activate_existing)

    # Apply any pending database schema migrations
    migration_error = run_migrations(status=set_startup_status)
    _flush_early_log()

    # Install Global Input Manager & Modal Dimmer Filter
    from cbpos.infrastructure.input_manager import InputManager
    from cbpos.ui.widgets.modal_dimmer import install_modal_dimmer_filter

    input_manager = InputManager()
    app.installEventFilter(input_manager)
    install_modal_dimmer_filter(app)

    # Initialize Theme (Load from settings or default to Dark)
    set_startup_status("startup.preparing_screen")
    from cbpos.core.services.theme_service import ThemeService

    # Inject stylesheet handler so ThemeService doesn't need PyQt imports
    ThemeService.set_stylesheet_handler(lambda css: app.setStyleSheet(css))
    saved_theme = ConfigService.get("theme")  # Returns "Dark" by default
    ThemeService.apply_theme(saved_theme)

    # Re-apply theme on language changes so font-family prioritizes the active script (#589)
    register_language_callback(lambda: ThemeService.apply_theme(ThemeService.current_theme))

    # Never run on an out-of-date schema -- a failed migration must block startup (#630).
    if migration_error:
        _close_splash()
        if not _recover_upgrade(migration_error):
            sys.exit(1)

    # Register Reports
    set_startup_status("startup.setting_up_reports")
    from cbpos.core.reports import register_all_reports

    register_all_reports()
    print("[BOOTSTRAP] Reports registered.")

    # PostgreSQL Network Mode Schema Gate (#799)
    from cbpos.ui.network_schema_gate import NetworkSchemaGate

    if not NetworkSchemaGate.check_and_gate():
        print("[BOOTSTRAP] Network schema gate blocked startup. Exiting.")
        _close_splash()
        sys.exit(0)

    # First-Run Setup & Database Check (#833, #791)
    from cbpos.core.services.database_setup_service import (
        DatabaseSetupService,
        DatabaseUnavailableError,
    )

    try:
        needs_db_setup = DatabaseSetupService.needs_setup()
    except DatabaseUnavailableError as e:
        from PyQt6.QtWidgets import QMessageBox

        from cbpos.i18n import _t

        logging.getLogger("cbpos.bootstrap").error("Database unavailable during startup check: %s", e)
        _close_splash()
        QMessageBox.critical(None, _t("db_setup.unavailable_title"), _t("db_setup.unavailable_body"))
        sys.exit(1)

    first_run = not ConfigService.get("setup_completed")
    admin_pin: str | None = None
    shop_type: str | None = ConfigService.get("shop_type")

    if first_run:
        from cbpos.ui.dialogs.setup_wizard import SetupWizard

        print("[BOOTSTRAP] First run detected - launching setup wizard...")
        _close_splash()
        wizard = SetupWizard(ask_admin_pin=needs_db_setup)
        if not wizard.exec():
            print("[BOOTSTRAP] Setup wizard cancelled. Exiting.")
            sys.exit(0)
        admin_pin = wizard.admin_pin
        shop_type = wizard.shop_type

    if needs_db_setup:
        from cbpos.ui.dialogs.database_setup_dialog import DatabaseSetupDialog

        print("[BOOTSTRAP] No database found - showing database setup dialog...")
        _close_splash()
        db_dialog = DatabaseSetupDialog()
        if not db_dialog.exec():
            print("[BOOTSTRAP] Database setup cancelled. Exiting.")
            sys.exit(0)

        # When settings existed but DB is new, prompt for admin PIN via AdminPinDialog
        if admin_pin is None:
            from cbpos.ui.dialogs.admin_pin_dialog import AdminPinDialog

            pin_dialog = AdminPinDialog()
            if not pin_dialog.exec():
                print("[BOOTSTRAP] Admin PIN setup cancelled. Exiting.")
                sys.exit(0)
            admin_pin = pin_dialog.pin()

        from PyQt6.QtWidgets import QMessageBox

        from cbpos.core.utils.error_messages import translate_error
        from cbpos.i18n import _t

        try:
            if db_dialog.choice == DatabaseSetupDialog.CHOICE_DEMO:
                print("[BOOTSTRAP] Creating demo database...")
                DatabaseSetupService.create_demo_database(admin_pin=admin_pin)
                print("[BOOTSTRAP] Demo database ready.")
            else:
                print("[BOOTSTRAP] Creating empty database...")
                DatabaseSetupService.create_empty_database(admin_pin=admin_pin, shop_type=shop_type)
                print("[BOOTSTRAP] Empty database ready.")
        except Exception as e:
            logging.getLogger("cbpos.bootstrap").error("Failed to initialize database: %s", e)
            _close_splash()
            QMessageBox.critical(
                None,
                _t("common.error"),
                _t("db_setup.create_failed", error=translate_error(str(e))),
            )
            sys.exit(1)

    if first_run:
        ConfigService.set("setup_completed", True)

    # Enforce data continuity for legacy customer records
    try:
        from cbpos.core.services.customer_credit_service import CustomerCreditService
        from cbpos.core.services.loyalty_service import LoyaltyService

        n_ledger = CustomerCreditService.backfill_missing_ledger_entries()
        n_loyalty = LoyaltyService.backfill_missing_loyalty_entries()
        if n_ledger or n_loyalty:
            print(f"[BOOTSTRAP] Backfilled {n_ledger} opening ledger entries and {n_loyalty} opening loyalty entries.")
    except Exception as e:
        print(f"[BOOTSTRAP] Ledger/Loyalty backfill failed: {e}")

    # Start scheduler timer for auto-report. Settings' save handler also
    # starts/stops this live when the checkbox changes (#320) -- this call
    # only covers the case where it was already enabled at launch.
    if ConfigService.get("auto_report_enabled"):
        try:
            from cbpos.core.services.scheduler_service import SchedulerService

            SchedulerService.start_timer()
            print("[BOOTSTRAP] Scheduler started.")
        except Exception as e:
            print(f"[BOOTSTRAP] Scheduler failed to start: {e}")

    # Register the manager-override handler so the core permission helper
    # can prompt for override without importing UI components itself.
    from cbpos.core.utils.permission_helper import set_override_handler
    from cbpos.ui.dialogs.manager_override_dialog import ManagerOverrideDialog

    def _manager_override(permission_code: str, parent=None):
        dialog = ManagerOverrideDialog(permission_code, parent)
        if dialog.exec():
            return dialog.authorized_user
        return None

    set_override_handler(_manager_override)

    # Launch main window
    main_window_cls = _load_main_window_class(set_startup_status)

    # Sales and refunds reach the receipt printer and cash drawer only
    # through this adapter (#733). Installed after the printing stage above
    # has loaded, so the splash still announces it.
    from cbpos.core.services.transaction_service import TransactionService
    from cbpos.infrastructure.hardware.print_worker_peripherals import PrintWorkerPeripherals

    TransactionService.use_peripherals(PrintWorkerPeripherals())

    set_startup_status("startup.preparing_counter")
    window = main_window_cls()
    _front["window"] = window
    window.showMaximized()  # Industrial apps usually run full screen

    # --- Multi-Terminal LAN Sync ---
    terminal_mode = ConfigService.get("terminal_mode") or "standalone"
    shared_secret = ConfigService.get("sync_shared_secret") or ""

    if terminal_mode in ("main", "terminal") and not shared_secret:
        print(
            "[BOOTSTRAP] LAN Sync is configured but no Shared Secret is set "
            "(Settings > Network > LAN Sync) — refusing to start sync "
            "unauthenticated."
        )
        window.sync_status.set_mode(terminal_mode)
        from cbpos.i18n import _t

        window.sync_status.set_config_error(_t("sync_status.error_shared_secret_required"))

    elif terminal_mode == "main":
        print("[BOOTSTRAP] Starting sync server (Main PC mode)...")
        from cbpos.infrastructure.sync_server import SyncServer

        set_startup_status("startup.starting_sync")
        sync_port = int(ConfigService.get("sync_server_port") or 5555)
        sync_server = SyncServer(port=sync_port)
        sync_server.started_signal.connect(window.sync_status.set_server_address)
        sync_server.terminal_connected.connect(window.sync_status.on_terminal_connected)
        sync_server.sync_completed.connect(window.sync_status.on_sync_completed)
        sync_server.error_signal.connect(window.sync_status.on_server_error)
        sync_server.start()
        window._sync_server = sync_server
        window.sync_status.set_mode("main")
        print(f"[BOOTSTRAP] Sync server starting on port {sync_port}")

    elif terminal_mode == "terminal":
        main_pc_address = ConfigService.get("main_pc_address") or ""
        if main_pc_address:
            print(f"[BOOTSTRAP] Starting sync client (Terminal mode) -> {main_pc_address}")
            set_startup_status("startup.connecting_main_pc")
            from cbpos.core.services.auth_service import AuthService
            from cbpos.infrastructure.sync_client import SyncClient

            terminal_id = ConfigService.get("terminal_id") or "TERM-01"
            sync_interval = int(ConfigService.get("sync_interval_seconds") or 3)
            sync_client = SyncClient(terminal_id, main_pc_address, sync_interval, shared_secret)
            sync_client.status_changed.connect(window.sync_status.set_state)
            sync_client.pending_changed.connect(window.sync_status.set_pending_count)
            sync_client.error_signal.connect(window.sync_status.on_sync_error)
            sync_client.sync_errors_updated.connect(window.sync_status.set_recent_errors)
            sync_client.sync_completed.connect(window.sync_status.on_client_sync_completed)
            sync_client.roles_changed.connect(AuthService.refresh_current_user)
            window.sync_status.retry_requested.connect(sync_client.trigger_sync)
            sync_client.start()
            window._sync_client = sync_client
            window.sync_status.set_mode("terminal")
            window.sync_status.set_server_address(main_pc_address)
        else:
            print("[BOOTSTRAP] Terminal mode but no main_pc_address configured")
            window.sync_status.set_mode("terminal")
            from cbpos.i18n import _t

            window.sync_status.set_config_error(_t("sync_status.error_main_pc_address_required"))
    else:
        window.sync_status.set_mode("standalone")

    # Kept up through LAN Sync start so its step shows too (#722).
    if _splash is not None:
        _splash.finish(window)
        _splash = None

    # Check for updates 3 seconds after startup if enabled in settings (non-blocking).
    # The thread reference is kept on the app object to prevent GC.
    from PyQt6.QtCore import QTimer

    from cbpos.core.services.update_service import UpdateService
    from cbpos.ui.dialogs.update_dialog import check_for_updates_async

    def _deferred_update_check():
        if UpdateService.should_check_on_startup():
            app._update_thread = check_for_updates_async(parent=window, silent=True)

    if UpdateService.should_check_on_startup():
        QTimer.singleShot(3000, _deferred_update_check)

    sys.exit(app.exec())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _report_crash(*sys.exc_info())
        sys.exit(1)
