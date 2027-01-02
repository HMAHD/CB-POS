import logging
import re
import time
import weakref
from collections.abc import Iterable
from datetime import datetime

from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from cbpos.core.database import Database
from cbpos.core.models import Document, SyncTerminal

logger = logging.getLogger(__name__)

# Pre-compiled regex for {seq:05d} or {seq} placeholders
_SEQ_RE = re.compile(r"\{seq(:.*?)?\}")
# Every {...} token, plus any stray brace that isn't part of one
_TOKEN_RE = re.compile(r"\{[^{}]*\}|[{}]")
# The only accepted sequence forms: {seq} or {seq:0Nd} with N 1-9
_VALID_SEQ_RE = re.compile(r"\{seq(?::0[1-9]d)?\}")
_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")
_STATIC_PLACEHOLDERS = ("{Y}", "{M}", "{D}", "{T}", "{terminal}")
_STATIC_SPLIT_RE = re.compile(r"(\{Y\}|\{M\}|\{D\}|\{T\}|\{terminal\})")
_DATE_WILDCARDS: dict[str, str] = {
    "{Y}": "____",
    "{M}": "__",
    "{D}": "__",
}
_LIKE_TOKEN_RE = re.compile(r"\\(.)|(_+)|(%)")
DOC_NUMBER_MAX_LENGTH: int = Document.__table__.c.document_number.type.length
_verified_terminal_prefixes: weakref.WeakKeyDictionary[Engine, set[str]] = weakref.WeakKeyDictionary()

DEFAULT_PATTERNS: dict[str, str] = {
    "SALE": "INV-{Y}-{seq:05d}",
    "PURCHASE": "GRN-{Y}-{seq:05d}",
    "PURCHASE_ORDER": "PO-{Y}-{seq:05d}",
    "RETURN": "CN-{Y}-{seq:05d}",
    "STOCK_COUNT": "STK-{Y}-{seq:05d}",
    "ADJUSTMENT": "ADJ-{Y}-{seq:05d}",
    "PROFORMA": "QUO-{Y}-{seq:05d}",
    "WARRANTY_CLAIM": "WC-{Y}-{seq:05d}",
}
_FALLBACK_PATTERN = "DOC-{Y}-{seq:05d}"
# Documents that synced tills (terminal_mode "main"/"terminal") number in
# their own local database and later push to the Main PC (receipts, credit
# notes and GRNs, #674/#679). Purchase orders, quotations and stock counts
# never leave the till, so they keep one series.
_TERMINAL_SCOPED_TYPES = ("SALE", "RETURN", "PURCHASE", "WARRANTY_CLAIM")
_SYNC_TERMINAL_MODES = ("main", "terminal")


class TerminalPrefixConflictError(ValueError):
    """Raised when two distinct terminal IDs normalize to the same document prefix."""


def _terminal_short(terminal_id: str) -> str:
    """Return the terminal prefix with non-alphanumerics removed: "TERM-01" -> "TERM01", "TILL-01" -> "TILL01" (#867)."""
    return re.sub(r"[^A-Za-z0-9]", "", terminal_id).upper()


def terminal_prefix(terminal_id: str) -> str:
    """Return the normalized document-number prefix for ``terminal_id``."""
    return _terminal_short(terminal_id)


def find_terminal_prefix_conflict(terminal_id: str, existing_terminal_ids: Iterable[str]) -> str | None:
    """Return a distinct existing terminal ID whose normalized prefix collides with ``terminal_id``.

    Existing terminal pairs such as ``TERM-01`` and ``TILL-01`` keep their
    legacy prefixes (``TERM01`` and ``TILL01``), while distinct IDs that fold
    to the same prefix (such as ``TERM-01`` and ``TERM01``) are rejected.
    Matching IDs ignoring surrounding whitespace and case are not conflicts.
    """
    candidate = (terminal_id or "").strip()
    candidate_prefix = _terminal_short(candidate)
    if not candidate_prefix:
        return None
    candidate_upper = candidate.upper()
    for existing in existing_terminal_ids:
        other = (existing or "").strip()
        if not other or other.upper() == candidate_upper:
            continue
        if _terminal_short(other) == candidate_prefix:
            return other
    return None


def _collect_active_sync_terminal_ids(session) -> list[str]:
    """Collect active (non-released) sync terminal IDs."""
    return [
        tid for (tid,) in session.query(SyncTerminal.terminal_id).filter(SyncTerminal.released.is_(False)).all() if tid
    ]


def _collect_document_terminal_ids(session) -> list[str]:
    """Collect distinct terminal IDs recorded on existing documents."""
    seen: list[str] = []
    for (tid,) in session.query(Document.terminal_id).filter(Document.terminal_id.isnot(None)).distinct().all():
        if tid:
            seen.append(tid)
    for (tid,) in (
        session.query(Document.origin_terminal_id).filter(Document.origin_terminal_id.isnot(None)).distinct().all()
    ):
        if tid:
            seen.append(tid)
    return seen


def _collect_existing_terminal_ids(session) -> list[str]:
    """Collect active sync terminal IDs and terminal IDs recorded on existing documents."""
    return _collect_active_sync_terminal_ids(session) + _collect_document_terminal_ids(session)


def _get_cache_engine(session) -> Engine | None:
    """Return the underlying SQLAlchemy Engine for caching, or None to bypass cache."""
    try:
        bind = session.get_bind()
        if bind is None:
            return None
        engine = getattr(bind, "engine", bind)
        return engine if isinstance(engine, Engine) else None
    except Exception:
        return None


def _raise_if_terminal_prefix_conflict(session, terminal_id: str) -> None:
    """Fail closed if ``terminal_id`` shares its rendered prefix with another terminal.

    Active ``SyncTerminal`` rows are always checked (tiny PK table). Historical
    ``Document`` ``DISTINCT`` scans run at most once per ``(engine, terminal_id)``
    until ``DocumentService.invalidate_terminal_prefix_cache()`` is called.
    """
    prefix = _terminal_short(terminal_id)
    if not prefix:
        raise TerminalPrefixConflictError(f"Terminal ID {terminal_id!r} has no usable prefix characters.")

    conflict = find_terminal_prefix_conflict(terminal_id, _collect_active_sync_terminal_ids(session))
    if conflict is not None:
        raise TerminalPrefixConflictError(
            f"Terminal ID {terminal_id!r} shares document prefix {prefix!r} with existing terminal {conflict!r}."
        )

    terminal_upper = terminal_id.strip().upper()
    engine = _get_cache_engine(session)
    if engine is not None:
        verified = _verified_terminal_prefixes.get(engine)
        if verified is not None and terminal_upper in verified:
            return

    conflict = find_terminal_prefix_conflict(terminal_id, _collect_document_terminal_ids(session))
    if conflict is not None:
        raise TerminalPrefixConflictError(
            f"Terminal ID {terminal_id!r} shares document prefix {prefix!r} with existing terminal {conflict!r}."
        )
    if engine is not None:
        _verified_terminal_prefixes.setdefault(engine, set()).add(terminal_upper)


def _check_max_length(number: str) -> None:
    """Fail closed if a generated document number exceeds the database column width."""
    if len(number) > DOC_NUMBER_MAX_LENGTH:
        raise ValueError(
            f"Generated document number {number!r} ({len(number)} chars) exceeds max length {DOC_NUMBER_MAX_LENGTH}."
        )


def _render_static(pattern: str, now: datetime, terminal_id: str) -> str:
    """Replace the date and terminal placeholders, leaving {seq} untouched."""
    terminal = _terminal_short(terminal_id)
    return (
        pattern.replace("{Y}", now.strftime("%Y"))
        .replace("{M}", now.strftime("%m"))
        .replace("{D}", now.strftime("%d"))
        .replace("{T}", terminal)
        .replace("{terminal}", terminal)
    )


def render_pattern(pattern: str, seq: int, now: datetime, terminal_id: str) -> str:
    """Render a document number pattern into a concrete number.

    Shared by generate_number() and the Settings preview so the two can
    never disagree.

    Args:
        pattern: Format such as ``"GRN-{Y}-{seq:05d}"``.
        seq: Sequence number to fill into ``{seq}``.
        now: Date used for ``{Y}``, ``{M}`` and ``{D}``.
        terminal_id: Terminal ID; its short suffix fills ``{T}``/``{terminal}``.

    Returns:
        The rendered document number.
    """
    rendered = _render_static(pattern, now, terminal_id)
    match = _SEQ_RE.search(rendered)
    if not match:
        return f"{rendered}{seq}"
    seq_str = ("{" + (match.group(1) or "") + "}").format(seq)
    return rendered.replace(match.group(0), seq_str)


def validate_doc_pattern(
    pattern: str,
    terminal_id: str = "TERM-01",
    *,
    doc_type: str = "",
    terminal_mode: str = "standalone",
) -> str | None:
    """Check a document number pattern before it is saved or used.

    Rules: not empty; exactly one ``{seq}``/``{seq:0Nd}`` (N 1-9) and it is
    the last thing in the pattern; only known placeholders; no ``%`` or
    ``_`` (they break the LIKE prefix search); usable terminal prefix when
    terminal scoping is active; final scoped rendered length fits the
    ``document_number`` column.

    Args:
        pattern: Format to check.
        terminal_id: Terminal ID used to measure the rendered length.
        doc_type: Optional document type so sync-mode auto-prefixing is included.
        terminal_mode: ``"standalone"``, ``"main"`` or ``"terminal"``.

    Returns:
        An i18n error key under ``settings.documents``, or None if valid.
    """
    if not pattern or not pattern.strip():
        return "settings.documents.fmt_error_empty"
    if any(ch in pattern for ch in ("%", "_", "\\")):
        return "settings.documents.fmt_error_bad_char"

    seq_tokens = []
    for token in _TOKEN_RE.findall(pattern):
        if token.startswith("{seq"):
            if not _VALID_SEQ_RE.fullmatch(token):
                return "settings.documents.fmt_error_bad_seq"
            seq_tokens.append(token)
        elif token not in _STATIC_PLACEHOLDERS:
            return "settings.documents.fmt_error_unknown_placeholder"

    if len(seq_tokens) != 1:
        return "settings.documents.fmt_error_seq_once"
    if not pattern.endswith(seq_tokens[0]):
        return "settings.documents.fmt_error_seq_not_last"

    scoped_pattern = terminal_scoped_pattern(pattern, doc_type, terminal_mode)
    if ("{T}" in scoped_pattern or "{terminal}" in scoped_pattern) and not _terminal_short(terminal_id):
        return "settings.documents.fmt_error_empty_terminal"

    # Leave room for at least five sequence digits on the final scoped format.
    if len(render_pattern(scoped_pattern, 99999, datetime.now(), terminal_id)) > DOC_NUMBER_MAX_LENGTH:
        return "settings.documents.fmt_error_too_long"
    return None


def terminal_scoped_pattern(pattern: str, doc_type: str, terminal_mode: str) -> str:
    """Put the terminal in front of a sale/return/GRN format on synced tills.

    In sync mode each till numbers receipts offline in its own database and
    pushes them to the Main PC, where ``document_number`` is unique. A shared
    ``INV-{Y}-{seq}`` series would hand two tills the same number, so unless
    the format already names the terminal, ``{T}-`` is prefixed. The result
    starts with the terminal, so each till's LIKE prefix (and sequence) is
    its own.

    Args:
        pattern: The (valid) stored format.
        doc_type: e.g. "SALE", "RETURN", "PURCHASE".
        terminal_mode: "standalone", "main" or "terminal".

    Returns:
        The format generate_number() actually uses.
    """
    if (
        doc_type in _TERMINAL_SCOPED_TYPES
        and terminal_mode in _SYNC_TERMINAL_MODES
        and "{T}" not in pattern
        and "{terminal}" not in pattern
    ):
        return "{T}-" + pattern
    return pattern


def _escape_like(text: str) -> str:
    """Escape SQL LIKE metacharacters using backslash as the explicit escape character."""
    return text.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")


def _search_prefix_segments(pattern: str, reset_period: str, now: datetime, terminal_id: str) -> list[tuple[bool, str]]:
    """Split the pre-sequence prefix into ``(is_wildcard, text)`` segments.

    Keeping literal text separate from date wildcards ensures literal ``%``,
    ``_``, or ``\\`` characters can never be mistaken for wildcard placeholders.
    """
    pre_seq = pattern.split("{seq", 1)[0]
    wildcard_tokens: set[str] = set()
    if reset_period == "YEARLY":
        wildcard_tokens = {"{M}", "{D}"}
    elif reset_period == "MONTHLY":
        wildcard_tokens = {"{D}"}
    elif reset_period == "NEVER":
        wildcard_tokens = {"{Y}", "{M}", "{D}"}

    segments: list[tuple[bool, str]] = []
    for part in _STATIC_SPLIT_RE.split(pre_seq):
        if not part:
            continue
        if part in wildcard_tokens:
            segments.append((True, _DATE_WILDCARDS[part]))
        elif part in _STATIC_PLACEHOLDERS:
            segments.append((False, _render_static(part, now, terminal_id)))
        else:
            segments.append((False, part))
    return segments


def _search_prefix(pattern: str, reset_period: str, now: datetime, terminal_id: str) -> str:
    """Build the escaped LIKE prefix (``escape="\\"``) that scopes the sequence.

    Uses fixed-width SQL ``_`` wildcards for date digits so adjacent date and
    sequence tokens (e.g. ``{Y}{M}{D}{seq:05d}``) cannot shift boundaries:
    - ``YEARLY`` wildcards ``{M}`` and ``{D}``.
    - ``MONTHLY`` wildcards ``{D}``.
    - ``NEVER`` wildcards ``{Y}``, ``{M}`` and ``{D}`` so the running counter
      continues without resetting across day, month, or year rollovers.
    """
    segments = _search_prefix_segments(pattern, reset_period, now, terminal_id)
    return "".join(text if is_wildcard else _escape_like(text) for is_wildcard, text in segments)


def _search_prefix_to_regex(search_prefix: str) -> re.Pattern[str]:
    """Compile an escaped ``_search_prefix()`` string to a full-match sequence regex."""
    parts: list[str] = ["^"]
    pos = 0
    for match in _LIKE_TOKEN_RE.finditer(search_prefix):
        if match.start() > pos:
            parts.append(re.escape(search_prefix[pos : match.start()]))
        escaped_char, underscores, percent = match.groups()
        if escaped_char is not None:
            parts.append(re.escape(escaped_char))
        elif underscores is not None:
            parts.append(rf"\d{{{len(underscores)}}}")
        elif percent is not None:
            parts.append(".*")
        pos = match.end()
    if pos < len(search_prefix):
        parts.append(re.escape(search_prefix[pos:]))
    parts.append(r"(\d+)$")
    return re.compile("".join(parts))


def _next_seq(session, search_prefix: str) -> int:
    """Return the sequence that follows the highest number under ``search_prefix``."""
    rows = (
        session.query(Document.document_number)
        .filter(Document.document_number.like(f"{search_prefix}%", escape="\\"))
        .all()
    )
    regex = _search_prefix_to_regex(search_prefix)
    max_seq = 0
    for (doc_num,) in rows:
        if not doc_num:
            continue
        match = regex.fullmatch(doc_num)
        if match:
            seq_val = int(match.group(1))
            if seq_val > max_seq:
                max_seq = seq_val

    return max_seq + 1


class DocumentService:
    """
    Service to generate unique document numbers (e.g., INV-2023-00001).
    """

    PREFIXES = {
        "SALE": "INV",
        "PURCHASE": "GRN",
        "RETURN": "CN",  # Credit Note
        "STOCK_COUNT": "STK",
        "ADJUSTMENT": "ADJ",
        "PROFORMA": "QUO",
        "WARRANTY_CLAIM": "WC",
    }

    @staticmethod
    def validate_pattern(pattern: str, terminal_id: str = "TERM-01", doc_type: str = "") -> str | None:
        """Validate ``pattern`` using the active terminal mode so scoped length is enforced."""
        from cbpos.core.services.config_service import ConfigService

        terminal_mode = ConfigService.get("terminal_mode") or "standalone"
        return validate_doc_pattern(pattern, terminal_id, doc_type=doc_type, terminal_mode=terminal_mode)

    @staticmethod
    def invalidate_terminal_prefix_cache() -> None:
        """Clear cached historical terminal-prefix verification results."""
        _verified_terminal_prefixes.clear()

    @staticmethod
    def find_terminal_prefix_conflict(terminal_id: str, session=None) -> str | None:
        """Return a distinct existing terminal ID sharing the rendered prefix of ``terminal_id``."""
        if session is not None:
            return find_terminal_prefix_conflict(terminal_id, _collect_existing_terminal_ids(session))
        with Database().get_session() as db_session:
            return find_terminal_prefix_conflict(terminal_id, _collect_existing_terminal_ids(db_session))

    @staticmethod
    def adds_terminal_prefix(pattern: str, doc_type: str) -> bool:
        """Return True if this till puts its terminal in front of ``pattern`` (see terminal_scoped_pattern())."""
        from cbpos.core.services.config_service import ConfigService

        terminal_mode = ConfigService.get("terminal_mode") or "standalone"
        return terminal_scoped_pattern(pattern, doc_type, terminal_mode) != pattern

    @staticmethod
    def preview_number(pattern: str, reset_period: str, terminal_id: str, doc_type: str = "") -> str:
        """Return the number the next document would get with this pattern.

        Read-only: nothing is reserved. Used by the Settings live preview.

        Args:
            pattern: A valid format (see validate_doc_pattern()).
            reset_period: YEARLY, MONTHLY or NEVER.
            terminal_id: Terminal ID for ``{T}``/``{terminal}``.
            doc_type: Document type, so the preview matches
                terminal_scoped_pattern() for sales/returns on synced tills.

        Returns:
            The rendered next number (sequence 1 if the lookup fails).
        """
        from cbpos.core.services.config_service import ConfigService

        pattern = terminal_scoped_pattern(pattern, doc_type, ConfigService.get("terminal_mode") or "standalone")
        now = datetime.now()
        seq = 1
        try:
            with Database().get_session() as session:
                seq = _next_seq(session, _search_prefix(pattern, reset_period, now, terminal_id))
        except Exception as e:
            logger.warning("Document number preview lookup failed: %s", e)
        return render_pattern(pattern, seq, now, terminal_id)

    @staticmethod
    def generate_number(doc_type: str, session=None) -> str:
        """Generate the next sequential document number for the given type.

        Supports configurable patterns and concurrency retries. A stored
        pattern that fails validate_doc_pattern() (settings.json can be
        hand-edited) is logged and replaced by the default pattern.

        Args:
            doc_type: e.g. "SALE", "RETURN", "PURCHASE", "PROFORMA".
            session: The caller's open session. When given, the number is
                read inside the caller's transaction (it sees the caller's
                own flushed documents, and nothing is committed here); the
                caller inserts the document in that same transaction and
                relies on the unique ``document_number`` index to catch a
                number another till took meanwhile. Errors propagate
                instead of yielding an ``ERR-`` number.

        Returns:
            The new document number.
        """
        from cbpos.core.services.config_service import ConfigService

        settings = ConfigService.get_all()
        default_pattern = DEFAULT_PATTERNS.get(doc_type, _FALLBACK_PATTERN)
        key = f"doc_format_{doc_type.lower()}"
        pattern = settings.get(key, default_pattern)
        reset_period = settings.get("doc_reset_period", "YEARLY")  # YEARLY, MONTHLY, NEVER
        terminal_id = settings.get("terminal_id", "TERM-01") or "TERM-01"
        terminal_mode = settings.get("terminal_mode") or "standalone"

        error = validate_doc_pattern(pattern, terminal_id, doc_type=doc_type, terminal_mode=terminal_mode)
        if error:
            logger.warning("Invalid %s %r (%s); using default %r", key, pattern, error, default_pattern)
            pattern = default_pattern
        pattern = terminal_scoped_pattern(pattern, doc_type, terminal_mode)

        now = datetime.now()
        uses_terminal = "{T}" in pattern or "{terminal}" in pattern
        if uses_terminal and not _terminal_short(terminal_id):
            raise TerminalPrefixConflictError(f"Terminal ID {terminal_id!r} has no usable prefix characters.")

        scoped_err = validate_doc_pattern(pattern, terminal_id, doc_type=doc_type, terminal_mode=terminal_mode)
        if scoped_err:
            raise ValueError(f"Final scoped pattern {pattern!r} is invalid ({scoped_err}).")

        search_prefix = _search_prefix(pattern, reset_period, now, terminal_id)

        if session is not None:
            if uses_terminal:
                _raise_if_terminal_prefix_conflict(session, terminal_id)
            final_number = render_pattern(pattern, _next_seq(session, search_prefix), now, terminal_id)
            _check_max_length(final_number)
            return final_number

        # Retry loop for concurrency. Use serializable isolation in network
        # mode to prevent two terminals from reading the same max sequence.
        max_retries = 5
        base_seq = None
        for attempt in range(max_retries):
            try:
                db = Database()
                with db.get_session(serializable=True) as session:
                    if uses_terminal:
                        _raise_if_terminal_prefix_conflict(session, terminal_id)
                    current_max = _next_seq(session, search_prefix)
                    if base_seq is None or current_max > base_seq:
                        base_seq = current_max
                    seq = base_seq + attempt
                    final_number = render_pattern(pattern, seq, now, terminal_id)
                    _check_max_length(final_number)

                    # Verify uniqueness within the same serializable
                    # transaction — concurrent terminals will block here.
                    exists = session.query(Document).filter_by(document_number=final_number).first()
                    if not exists:
                        return final_number

                    # Number already exists — retry with next sequence
                    logger.info("Document number %s already exists, retrying...", final_number)

            except (TerminalPrefixConflictError, ValueError):
                raise
            except IntegrityError:
                logger.warning("Document number collision on attempt %d, retrying...", attempt + 1)
                time.sleep(0.05)
            except Exception as e:
                logger.error("Error generating document number: %s", e)
                if attempt == max_retries - 1:
                    import uuid

                    return f"ERR-{uuid.uuid4().hex[:8].upper()}"

        return "ERR-TIMEOUT"
