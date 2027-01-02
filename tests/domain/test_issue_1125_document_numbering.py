"""Regression tests for #1125 Batch 2: AU11 Document Numbering (C09, C10, C11, C12)."""

from datetime import datetime

import pytest

from cbpos.core.models import Document, SyncTerminal, User
from cbpos.core.services import document_service
from cbpos.core.services.config_service import ConfigService
from cbpos.core.services.document_service import (
    DOC_NUMBER_MAX_LENGTH,
    DocumentService,
    render_pattern,
    validate_doc_pattern,
)


@pytest.fixture(autouse=True)
def _reset_terminal_prefix_cache():
    DocumentService.invalidate_terminal_prefix_cache()
    yield
    DocumentService.invalidate_terminal_prefix_cache()


@pytest.fixture
def user(db_session):
    u = User(username="doc1125_user", pin_hash="x", role_id=None, is_active=True)
    db_session.add(u)
    db_session.flush()
    return u


def _settings(monkeypatch, **overrides):
    data = {
        "doc_reset_period": "YEARLY",
        "terminal_id": "TERM-01",
        "terminal_mode": "standalone",
        **overrides,
    }
    monkeypatch.setattr(ConfigService, "get_all", lambda: dict(data))
    monkeypatch.setattr(ConfigService, "get", lambda key, default=None: data.get(key, default))
    return data


def _save(db_session, user, number, *, terminal_id=None, origin_terminal_id=None):
    db_session.add(
        Document(
            document_number=number,
            type="document",
            user_id=user.id,
            terminal_id=terminal_id,
            origin_terminal_id=origin_terminal_id,
        )
    )
    db_session.flush()


class _FixedDatetime:
    """Minimal datetime replacement whose now() returns a fixed instant."""

    def __init__(self, instant: datetime):
        self._instant = instant

    def now(self) -> datetime:
        return self._instant


class TestC09TerminalPrefixUniqueness:
    def test_issue_1125_c09_existing_pairs_preserve_legacy_prefix(self):
        """Existing terminal IDs keep their legacy normalized prefixes (#867)."""
        now = datetime(2026, 3, 15)
        assert render_pattern("{T}-INV-{Y}-{seq:05d}", 1, now, "TERM-01") == "TERM01-INV-2026-00001"
        assert render_pattern("{T}-INV-{Y}-{seq:05d}", 1, now, "TILL-01") == "TILL01-INV-2026-00001"
        assert render_pattern("{T}-INV-{Y}-{seq:05d}", 1, now, "TERM-02") == "TERM02-INV-2026-00001"

    def test_issue_1125_c09_helper_detects_colliding_terminal_ids(self):
        """Distinct terminal IDs that normalize to the same prefix are flagged."""
        assert document_service.find_terminal_prefix_conflict("TERM01", ["TERM-01"]) == "TERM-01"
        assert document_service.find_terminal_prefix_conflict("AB-1", ["A-B1"]) == "A-B1"
        assert document_service.find_terminal_prefix_conflict("T0-1", ["T-01"]) == "T-01"
        # Same terminal (case-insensitive) or distinct prefixes must not conflict.
        assert document_service.find_terminal_prefix_conflict("TERM-01", ["TERM-01"]) is None
        assert document_service.find_terminal_prefix_conflict("term-01", ["TERM-01"]) is None
        assert document_service.find_terminal_prefix_conflict("TILL-01", ["TERM-01"]) is None

    def test_issue_1125_c09_generate_number_rejects_sync_terminal_prefix_collision(self, db_session, user, monkeypatch):
        """generate_number() fails closed if an active SyncTerminal shares the rendered prefix."""
        db_session.add(SyncTerminal(terminal_id="TERM-01", db_instance_id="inst-1", released=False))
        db_session.flush()
        _settings(monkeypatch, terminal_mode="terminal", terminal_id="TERM01", doc_format_sale="INV-{Y}-{seq:05d}")

        with pytest.raises(document_service.TerminalPrefixConflictError):
            DocumentService.generate_number("SALE", session=db_session)

        # Also fails closed without an explicit session instead of returning ERR-XXXX.
        with pytest.raises(document_service.TerminalPrefixConflictError):
            DocumentService.generate_number("SALE")

    def test_issue_1125_c09_generate_number_rejects_document_history_prefix_collision(
        self, db_session, user, monkeypatch
    ):
        """generate_number() fails closed if existing documents use a colliding origin_terminal_id."""
        _save(
            db_session,
            user,
            "TERM01-INV-2026-00001",
            terminal_id="TERM-01",
            origin_terminal_id="TERM-01",
        )
        _settings(monkeypatch, terminal_mode="terminal", terminal_id="TERM01", doc_format_sale="INV-{Y}-{seq:05d}")

        with pytest.raises(document_service.TerminalPrefixConflictError):
            DocumentService.generate_number("SALE", session=db_session)

    def test_issue_1125_c09_released_terminal_without_docs_does_not_conflict(self, db_session, monkeypatch):
        """A released SyncTerminal with no colliding active records does not block a new ID."""
        db_session.add(SyncTerminal(terminal_id="TERM-01", db_instance_id="inst-1", released=True))
        db_session.flush()
        _settings(monkeypatch, terminal_mode="terminal", terminal_id="TERM01", doc_format_sale="INV-{Y}-{seq:05d}")

        num = DocumentService.generate_number("SALE", session=db_session)
        assert num.startswith("TERM01-INV-")

    def test_issue_1125_c09_empty_normalized_terminal_prefix_rejected(self, monkeypatch):
        """Terminal IDs with no alphanumeric characters cannot be used with {T} scoping."""
        assert (
            validate_doc_pattern("INV-{Y}-{seq:05d}", "---", doc_type="SALE", terminal_mode="terminal")
            == "settings.documents.fmt_error_empty_terminal"
        )
        assert (
            validate_doc_pattern("{T}-{seq:05d}", "---", doc_type="SALE", terminal_mode="standalone")
            == "settings.documents.fmt_error_empty_terminal"
        )

    def test_issue_1125_c09_second_generate_skips_documents_distinct_scans(self, db_session, user, monkeypatch):
        """After the first verified checkout, repeat generate_number() calls run zero DISTINCT scans on documents."""
        from sqlalchemy import event

        _settings(monkeypatch, terminal_mode="terminal", terminal_id="TERM-01", doc_format_sale="INV-{Y}-{seq:05d}")
        engine = db_session.get_bind().engine
        sql_log: list[str] = []

        def _capture(conn, cursor, statement, parameters, context, executemany):
            sql_log.append(statement)

        event.listen(engine, "before_cursor_execute", _capture)
        try:
            DocumentService.generate_number("SALE", session=db_session)
            first_distinct = [s for s in sql_log if "DISTINCT" in s.upper() and "DOCUMENTS" in s.upper()]
            assert len(first_distinct) == 2

            sql_log.clear()
            DocumentService.generate_number("SALE", session=db_session)
            second_distinct = [s for s in sql_log if "DISTINCT" in s.upper() and "DOCUMENTS" in s.upper()]
            assert second_distinct == []

            # Explicit invalidation forces a fresh scan on the next call.
            DocumentService.invalidate_terminal_prefix_cache()
            sql_log.clear()
            DocumentService.generate_number("SALE", session=db_session)
            third_distinct = [s for s in sql_log if "DISTINCT" in s.upper() and "DOCUMENTS" in s.upper()]
            assert len(third_distinct) == 2
        finally:
            event.remove(engine, "before_cursor_execute", _capture)


class TestC10ScopedFormatLength:
    @pytest.mark.parametrize(
        ("total_len", "expected_valid"),
        [
            (49, True),
            (50, True),
            (51, False),
        ],
    )
    def test_issue_1125_c10_standalone_rendered_length_boundary(self, total_len, expected_valid):
        assert DOC_NUMBER_MAX_LENGTH == 50
        prefix = "A" * (total_len - 5)
        pattern = f"{prefix}{{seq:05d}}"
        assert len(render_pattern(pattern, 99999, datetime(2026, 3, 15), "TERM-01")) == total_len
        err = validate_doc_pattern(pattern, "TERM-01", doc_type="SALE", terminal_mode="standalone")
        assert (err is None) is expected_valid

    @pytest.mark.parametrize(
        ("total_len", "expected_valid"),
        [
            (49, True),
            (50, True),
            (51, False),
        ],
    )
    def test_issue_1125_c10_scoped_rendered_length_boundary(self, total_len, expected_valid):
        """In sync mode, auto-prefixed ``TERM01-`` (7 chars) counts toward the 50-char limit."""
        prefix_len = total_len - len("TERM01-") - 5
        pattern = f"{'A' * prefix_len}{{seq:05d}}"
        scoped = f"{{T}}-{pattern}"
        assert len(render_pattern(scoped, 99999, datetime(2026, 3, 15), "TERM-01")) == total_len
        err = validate_doc_pattern(pattern, "TERM-01", doc_type="SALE", terminal_mode="terminal")
        assert (err is None) is expected_valid

    def test_issue_1125_c10_generate_number_falls_back_when_scoped_pattern_too_long(
        self, db_session, user, monkeypatch, caplog
    ):
        """Raw 46-char pattern becomes 53 chars after ``TERM01-``; generator must fall back to default."""
        raw_pattern = "A" * 41 + "{seq:05d}"
        assert len(render_pattern(raw_pattern, 99999, datetime(2026, 3, 15), "TERM-01")) == 46
        _settings(monkeypatch, terminal_mode="terminal", terminal_id="TERM-01", doc_format_sale=raw_pattern)

        num = DocumentService.generate_number("SALE", session=db_session)
        assert len(num) <= DOC_NUMBER_MAX_LENGTH
        assert num.startswith(f"TERM01-INV-{datetime.now():%Y}-00001")
        assert any(raw_pattern in r.getMessage() for r in caplog.records)

    def test_issue_1125_c10_generate_number_rejects_overflow_past_max_length(self, db_session, user, monkeypatch):
        """If a 50-char pattern rolls over to a 6-digit seq (51 chars), generate_number fails closed."""
        pattern = "A" * 45 + "{seq:05d}"
        _save(db_session, user, "A" * 45 + "99999")
        _settings(monkeypatch, doc_format_sale=pattern, doc_reset_period="NEVER")

        with pytest.raises(ValueError, match=str(DOC_NUMBER_MAX_LENGTH)):
            DocumentService.generate_number("SALE", session=db_session)


class TestC11NeverSpansDates:
    def test_issue_1125_c11_never_continues_across_year_rollover(self, db_session, user, monkeypatch):
        """NEVER keeps a continuous counter even when the format includes {Y}."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}-{seq:05d}", doc_reset_period="NEVER")
        _save(db_session, user, "INV-2026-00019")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2027, 1, 1)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2027-00020"

    def test_issue_1125_c11_never_continues_across_month_rollover(self, db_session, user, monkeypatch):
        """NEVER keeps a continuous counter across month rollover with {Y}-{M}."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}-{M}-{seq:05d}", doc_reset_period="NEVER")
        _save(db_session, user, "INV-2026-03-00019")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2026, 4, 1)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026-04-00020"

    def test_issue_1125_c11_never_continues_across_day_rollover_compact(self, db_session, user, monkeypatch):
        """NEVER keeps a continuous counter across year/month/day rollover with compact {Y}{M}{D}."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}{M}{D}-{seq:05d}", doc_reset_period="NEVER")
        _save(db_session, user, "INV-20261231-00019")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2027, 1, 1)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-20270101-00020"


class TestC12AdjacentDateTokens:
    @pytest.mark.parametrize("reset_period", ["YEARLY", "MONTHLY", "NEVER"])
    def test_issue_1125_c12_adjacent_month_day_and_seq_advances_00019_to_00020(
        self, db_session, user, monkeypatch, reset_period
    ):
        """Adjacent {Y}{M}{D}{seq:05d} must match fixed date widths so 00019 becomes 00020."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}{M}{D}{seq:05d}", doc_reset_period=reset_period)
        _save(db_session, user, "INV-2026031500019")
        # Non-matching malformed/short rows must be ignored.
        _save(db_session, user, "INV-20260315")
        _save(db_session, user, "INV-2026ABCD00099")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2026, 3, 15)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026031500020"

    def test_issue_1125_c12_monthly_resets_when_month_changes_adjacent_tokens(self, db_session, user, monkeypatch):
        """MONTHLY with adjacent {Y}{M}{D}{seq:05d} ignores previous month and advances within current month."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}{M}{D}{seq:05d}", doc_reset_period="MONTHLY")
        _save(db_session, user, "INV-2026031500019")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2026, 4, 1)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026040100001"
        _save(db_session, user, "INV-2026040100019")
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026040100020"

    def test_issue_1125_c12_yearly_ignores_previous_year_adjacent_tokens(self, db_session, user, monkeypatch):
        """YEARLY with adjacent {Y}{M}{D}{seq:05d} ignores previous year and advances within current year."""
        _settings(monkeypatch, doc_format_sale="INV-{Y}{M}{D}{seq:05d}", doc_reset_period="YEARLY")
        _save(db_session, user, "INV-2025123100019")

        monkeypatch.setattr(document_service, "datetime", _FixedDatetime(datetime(2026, 1, 2)))
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026010200001"
        _save(db_session, user, "INV-2026010100019")
        assert DocumentService.generate_number("SALE", session=db_session) == "INV-2026010200020"

    def test_issue_1125_c12_validate_rejects_backslash_percent_underscore(self):
        """Pattern validation rejects SQL LIKE metacharacters including backslash."""
        for bad in ("INV\\{seq:05d}", "INV%{seq:05d}", "INV_{seq:05d}"):
            assert validate_doc_pattern(bad) == "settings.documents.fmt_error_bad_char"

    @pytest.mark.parametrize(
        ("pattern", "matching_doc", "decoy_doc"),
        [
            ("INV_A-{seq:05d}", "INV_A-00019", "INVXA-00099"),
            ("INV%A-{seq:05d}", "INV%A-00019", "INVXYZA-00099"),
            ("INV\\A-{seq:05d}", "INV\\A-00019", "INVA-00099"),
        ],
    )
    def test_issue_1125_c12_literal_like_chars_are_escaped(self, db_session, user, pattern, matching_doc, decoy_doc):
        """Structured segments escape literal _, %, and \\ so LIKE and regex stay exact."""
        _save(db_session, user, matching_doc)
        _save(db_session, user, decoy_doc)
        prefix = document_service._search_prefix(pattern, "YEARLY", datetime(2026, 3, 15), "TERM-01")
        assert document_service._next_seq(db_session, prefix) == 20

    def test_issue_1125_c12_literal_underscore_with_adjacent_date_wildcards(self, db_session, user):
        """Literal underscore stays escaped even alongside fixed-width date wildcards."""
        _save(db_session, user, "INV_A-2026031500019")
        _save(db_session, user, "INV0A-2026031500099")
        prefix = document_service._search_prefix("INV_A-{Y}{M}{D}{seq:05d}", "YEARLY", datetime(2026, 3, 15), "TERM-01")
        assert prefix == r"INV\_A-2026____"
        assert document_service._next_seq(db_session, prefix) == 20
