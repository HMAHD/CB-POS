import hashlib
import logging
from datetime import datetime, timedelta

import bcrypt
from sqlalchemy.orm import joinedload

from cbpos.core.database import Database
from cbpos.core.models import LoginThrottle, Role, User

logger = logging.getLogger(__name__)


def _get_max_attempts() -> int:
    """Get max failed login attempts from config (fallback: 5)."""
    try:
        from cbpos.core.services.config_service import ConfigService

        return int(ConfigService.get("max_login_attempts") or 5)
    except Exception as e:
        logger.debug("Could not read 'max_login_attempts' from config, using fallback. Error: %s", e)
        return 5


def _get_lockout_duration() -> int:
    """Get lockout duration in seconds from config (fallback: 300)."""
    try:
        from cbpos.core.services.config_service import ConfigService

        return int(ConfigService.get("lockout_duration_seconds") or 300)
    except Exception as e:
        logger.debug("Could not read 'lockout_duration_seconds' from config, using fallback. Error: %s", e)
        return 300


class AuthService:
    """Service to handle user authentication and session management.

    Security features:

    - bcrypt PIN hashing with automatic migration from legacy SHA-256
    - Terminal-level brute-force protection: configurable lockout
      (default 5 min after 5 failed attempts), persists across restarts
      in the login_throttle table and is shared across all PIN authentication.
    """

    _current_user: User | None = None

    # ------------------------------------------------------------------
    # PIN hashing helpers (used by UserService and seed script too)
    # ------------------------------------------------------------------

    @staticmethod
    def hash_pin(pin: str) -> str:
        """Hash a PIN using bcrypt.

        Args:
            pin: The plaintext PIN string.

        Returns:
            The bcrypt hash as a UTF-8 string.
        """
        return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    @staticmethod
    def _is_legacy_hash(pin_hash: str) -> bool:
        """Check whether a stored hash is a legacy SHA-256 hex digest (64 hex chars)."""
        return len(pin_hash) == 64 and all(c in "0123456789abcdef" for c in pin_hash)

    @staticmethod
    def _verify_against_hash(pin: str, stored_hash: str) -> bool:
        """Verify a plaintext PIN against a stored hash.

        Supports both legacy SHA-256 hashes and modern bcrypt hashes.
        """
        if AuthService._is_legacy_hash(stored_hash):
            return hashlib.sha256(pin.encode()).hexdigest() == stored_hash
        try:
            return bcrypt.checkpw(pin.encode("utf-8"), stored_hash.encode("utf-8"))
        except (ValueError, TypeError):
            return False

    # ------------------------------------------------------------------
    # Terminal-level brute-force protection
    # ------------------------------------------------------------------

    @staticmethod
    def _get_terminal_throttle(session, terminal_id: str) -> LoginThrottle:
        """Fetch or create the LoginThrottle row for a terminal."""
        throttle = session.get(LoginThrottle, terminal_id)
        if not throttle:
            throttle = LoginThrottle(terminal_id=terminal_id, consecutive_failures=0, locked_until=None)
            session.add(throttle)
            session.flush()
        return throttle

    @staticmethod
    def _is_terminal_locked(session, terminal_id: str) -> bool:
        """Check if terminal is currently locked out, clearing expired lockouts."""
        throttle = AuthService._get_terminal_throttle(session, terminal_id)
        if throttle.locked_until:
            now = datetime.now()
            if throttle.locked_until > now:
                return True
            # Lockout expired
            throttle.locked_until = None
            throttle.consecutive_failures = 0
            session.flush()
        return False

    @staticmethod
    def _record_terminal_failure(session, terminal_id: str) -> None:
        """Increment failed attempts on the terminal, locking and auditing if threshold reached."""
        throttle = AuthService._get_terminal_throttle(session, terminal_id)
        throttle.consecutive_failures += 1
        max_attempts = _get_max_attempts()
        if throttle.consecutive_failures >= max_attempts:
            duration = _get_lockout_duration()
            now = datetime.now()
            throttle.locked_until = now + timedelta(seconds=duration)
            throttle.consecutive_failures = 0
            logger.warning(
                "Terminal '%s' locked for %ds after %d failed attempts",
                terminal_id,
                duration,
                max_attempts,
            )
            try:
                from cbpos.core.models import AuditLog

                log = AuditLog(
                    user_id=None,
                    action="Terminal Locked Out",
                    event_type="LOCKOUT",
                    terminal_id=terminal_id,
                    details=f"{max_attempts} wrong PINs",
                )
                session.add(log)
            except Exception as e:
                logger.error("Failed to write lockout audit log: %s", e)
        session.commit()

    @staticmethod
    def _record_terminal_success(session, terminal_id: str) -> None:
        """Reset consecutive failures on successful authentication."""
        throttle = AuthService._get_terminal_throttle(session, terminal_id)
        if throttle.consecutive_failures or throttle.locked_until:
            throttle.consecutive_failures = 0
            throttle.locked_until = None
            session.flush()

    @staticmethod
    def get_terminal_lockout_seconds() -> int:
        """Return the remaining lockout seconds for this terminal, or 0 if not locked."""
        from cbpos.core.services.config_service import ConfigService

        terminal_id = ConfigService.get("terminal_id") or "TERM-01"
        try:
            db = Database()
            with db.get_session() as session:
                throttle = session.get(LoginThrottle, terminal_id)
                if not throttle or not throttle.locked_until:
                    return 0
                now = datetime.now()
                if throttle.locked_until <= now:
                    return 0
                duration = _get_lockout_duration()
                remaining = int((throttle.locked_until - now).total_seconds())
                return max(0, min(remaining, duration))
        except Exception:
            return 0

    @staticmethod
    def get_terminal_failures_remaining() -> int:
        """Return number of failed attempts remaining before terminal lockout."""
        from cbpos.core.services.config_service import ConfigService

        terminal_id = ConfigService.get("terminal_id") or "TERM-01"
        max_attempts = _get_max_attempts()
        try:
            db = Database()
            with db.get_session() as session:
                throttle = session.get(LoginThrottle, terminal_id)
                failures = throttle.consecutive_failures if throttle else 0
                return max(0, max_attempts - failures)
        except Exception:
            return max_attempts

    # ------------------------------------------------------------------
    # Core authentication
    # ------------------------------------------------------------------

    @staticmethod
    def _match_active_user(session, pin: str) -> User | None:
        """Find an active user matching the given PIN and handle hash migration.

        Eagerly loads role and permissions, and expunges the user and its
        role before returning so the detached object can be used safely
        after the session closes.
        """
        from cbpos.core.services.config_service import ConfigService

        terminal_id = ConfigService.get("terminal_id") or "TERM-01"

        if AuthService._is_terminal_locked(session, terminal_id):
            logger.warning("PIN attempt rejected: terminal '%s' is locked", terminal_id)
            return None

        users = (
            session.query(User)
            .options(joinedload(User.role).joinedload(Role.permissions))
            .filter(User.is_active.is_(True))
            .all()
        )

        matched_user = None
        for user in users:
            if AuthService._verify_against_hash(pin, user.pin_hash):
                matched_user = user
                break

        if not matched_user:
            logger.warning("Failed authentication attempt with PIN")
            AuthService._record_terminal_failure(session, terminal_id)
            return None

        # --- Successful match ---
        AuthService._record_terminal_success(session, terminal_id)

        # Migrate legacy SHA-256 hash to bcrypt transparently
        if AuthService._is_legacy_hash(matched_user.pin_hash):
            matched_user.pin_hash = AuthService.hash_pin(pin)
            logger.info("Migrated PIN hash to bcrypt for user '%s'", matched_user.username)

        # Detach user and role to keep available after session close
        if matched_user.role:
            _ = matched_user.role.name  # Force load
            _ = list(matched_user.role.permissions)
            for perm in matched_user.role.permissions:
                _ = perm.code
                session.expunge(perm)
            session.expunge(matched_user.role)
        session.expunge(matched_user)

        return matched_user

    @staticmethod
    def login(pin: str) -> User | None:
        """Verify the provided PIN against the database and log the user in.

        Sets `_current_user`, writes a LOGIN audit log, and checks for concurrent sessions.
        Includes brute-force protection and automatic migration from
        legacy SHA-256 hashes to bcrypt on successful login.

        Args:
            pin: The PIN entered by the user.

        Returns:
            The User object if authentication is successful, else None.
        """
        db = Database()
        with db.get_session() as session:
            user = AuthService._match_active_user(session, pin)
            if not user:
                return None

            AuthService._current_user = user

            # Log login and check for concurrent sessions
            try:
                from cbpos.core.models import AuditLog
                from cbpos.core.services.config_service import ConfigService

                terminal_id = ConfigService.get("terminal_id") or "TERM-01"

                # Warn if user is already logged in on another terminal
                # (check audit log for LOGIN without matching LOGOUT)
                last_login = (
                    session.query(AuditLog)
                    .filter(
                        AuditLog.user_id == user.id,
                        AuditLog.event_type == "LOGIN",
                        AuditLog.terminal_id != terminal_id,
                    )
                    .order_by(AuditLog.timestamp.desc())
                    .first()
                )
                if last_login:
                    # Check if there's a logout after it
                    last_logout = (
                        session.query(AuditLog)
                        .filter(
                            AuditLog.user_id == user.id,
                            AuditLog.event_type == "LOGOUT",
                            AuditLog.terminal_id == last_login.terminal_id,
                            AuditLog.timestamp > last_login.timestamp,
                        )
                        .first()
                    )
                    if not last_logout:
                        logger.warning(
                            "User '%s' may be logged in on terminal '%s' "
                            "(no logout recorded). Concurrent session detected.",
                            user.username,
                            last_login.terminal_id,
                        )

                log = AuditLog(
                    user_id=user.id,
                    action="User Login",
                    event_type="LOGIN",
                    terminal_id=terminal_id,
                    details="Successful login via PIN",
                )
                session.add(log)
                session.commit()
            except Exception as e:
                session.rollback()
                logger.error("Failed to write login audit log: %s", e)

            return user

    verify_pin = login  # Deprecated alias for login(); callers should use login() or authenticate_pin()

    @staticmethod
    def authenticate_pin(pin: str) -> User | None:
        """Authenticate a user by PIN without altering the currently logged-in session.

        Used for manager overrides. Writes an OVERRIDE_AUTH audit log on success,
        recording which cashier's session was active at the time.

        Args:
            pin: The PIN entered by the authorizer.

        Returns:
            The User object if authentication is successful, else None.
        """
        db = Database()
        with db.get_session() as session:
            user = AuthService._match_active_user(session, pin)
            if not user:
                return None

            try:
                from cbpos.core.models import AuditLog
                from cbpos.core.services.config_service import ConfigService

                current_user = AuthService.get_current_user()
                cashier_desc = f"for {current_user.username}" if current_user else "for <none>"
                terminal_id = ConfigService.get("terminal_id") or "TERM-01"

                log = AuditLog(
                    user_id=user.id,
                    action="Manager Override Authenticated",
                    event_type="OVERRIDE_AUTH",
                    terminal_id=terminal_id,
                    details=cashier_desc,
                )
                session.add(log)
                session.commit()
            except Exception as e:
                session.rollback()
                logger.error("Failed to write override audit log: %s", e)

            return user

    @staticmethod
    def is_admin_user(user: User | None) -> bool:
        """Return True if the user exists and holds an admin role."""
        role = user.role if user is not None else None
        return role is not None and (role.access_level >= 9 or role.name == "Admin")

    @staticmethod
    def verify_admin_pin(pin: str) -> User | None:
        """Authenticate a PIN without switching session and require admin privileges.

        Delegates to ``authenticate_pin`` so brute-force lockout and OVERRIDE_AUTH
        audit logging still apply. Returns the detached ``User`` (with ``role``
        loaded) if authentication succeeds and the user is an admin, else ``None``.
        """
        user = AuthService.authenticate_pin(pin)
        if not AuthService.is_admin_user(user):
            return None
        return user

    @staticmethod
    def check_own_pin(user_id: int, pin: str) -> bool:
        """Verify the PIN for a specific user without altering the active session.

        Used by ProfileDialog to confirm the user's current PIN.

        Args:
            user_id: ID of the user being verified.
            pin: The plaintext PIN to check.

        Returns:
            True if PIN matches and user is active, else False.
        """
        from cbpos.core.services.config_service import ConfigService

        terminal_id = ConfigService.get("terminal_id") or "TERM-01"

        db = Database()
        with db.get_session() as session:
            if AuthService._is_terminal_locked(session, terminal_id):
                return False

            user = session.query(User).filter(User.id == user_id, User.is_active.is_(True)).first()
            if not user or not AuthService._verify_against_hash(pin, user.pin_hash):
                AuthService._record_terminal_failure(session, terminal_id)
                return False

            AuthService._record_terminal_success(session, terminal_id)
            session.commit()
            return True

    @staticmethod
    def is_pin_in_use(pin: str, exclude_user_id: int | None = None) -> bool:
        """Check whether a plaintext PIN is already in use by any active user.

        Args:
            pin: The plaintext PIN to check.
            exclude_user_id: Optional user ID to exclude (e.g. current user during edit).

        Returns:
            True if another active user matches this PIN, else False.
        """
        db = Database()
        with db.get_session() as session:
            query = session.query(User).filter(User.is_active.is_(True))
            if exclude_user_id is not None:
                query = query.filter(User.id != exclude_user_id)
            users = query.all()
            return any(AuthService._verify_against_hash(pin, user.pin_hash) for user in users)

    @staticmethod
    def get_current_user() -> User | None:
        """Return the currently logged-in user."""
        return AuthService._current_user

    @classmethod
    def refresh_current_user(cls) -> User | None:
        """Reload the currently logged-in user's role and permissions from the database.

        Called when catalog sync updates roles or permissions on a till (#872).
        """
        if cls._current_user is None:
            return None

        user_id = cls._current_user.id
        db = Database()
        with db.get_session() as session:
            user = (
                session.query(User)
                .options(joinedload(User.role).joinedload(Role.permissions))
                .filter(User.id == user_id)
                .first()
            )
            if not user or not user.is_active:
                cls._current_user = None
                return None

            if user.role:
                _ = user.role.name
                _ = list(user.role.permissions)
                for perm in user.role.permissions:
                    _ = perm.code
                    session.expunge(perm)
                session.expunge(user.role)
            session.expunge(user)
            cls._current_user = user
            logger.info("Refreshed permissions for current user '%s'", user.username)
            return user

    @staticmethod
    def logout(reason: str = "LOGOUT"):
        """Clear the current user session and record audit log."""
        if AuthService._current_user:
            try:
                db = Database()
                with db.get_session() as session:
                    from cbpos.core.models import AuditLog
                    from cbpos.core.services.config_service import ConfigService

                    terminal_id = ConfigService.get("terminal_id") or "TERM-01"
                    action = "Session Timeout" if reason == "TIMEOUT" else "User Logout"
                    details = "Auto-logout due to inactivity" if reason == "TIMEOUT" else "Manual logout"
                    log = AuditLog(
                        user_id=AuthService._current_user.id,
                        action=action,
                        event_type=reason,
                        terminal_id=terminal_id,
                        details=details,
                    )
                    session.add(log)
                    session.commit()
            except Exception as e:
                logger.error("Failed to write logout audit log: %s", e)

        AuthService._current_user = None
