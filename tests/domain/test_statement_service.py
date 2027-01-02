"""Tests for StatementService customer account statements."""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from cbpos.core.models import Customer, CustomerLedgerEntry, Permission, Role, User
from cbpos.core.services.statement_service import StatementService


class TestStatementService:
    """Unit tests for StatementService."""

    _phone_counter = 0

    def _create_customer(self, db_session, debt: Decimal = Decimal("0")) -> Customer:
        """Helper to create a test customer."""
        TestStatementService._phone_counter += 1
        customer = Customer(
            name="Test Customer",
            phone=f"077{TestStatementService._phone_counter:07d}",
            current_debt=debt,
            credit_limit=Decimal("10000"),
        )
        db_session.add(customer)
        db_session.flush()
        return customer

    _user_counter = 0

    def _create_user(self, db_session) -> User:
        """Helper to create a test user."""
        TestStatementService._user_counter += 1
        n = TestStatementService._user_counter
        perm = Permission(code=f"test_stmt_{n}")
        role = Role(name=f"TestRole_Stmt_{n}", permissions=[perm])
        user = User(username=f"test_stmt_user_{n}", pin_hash="hash", role=role)
        db_session.add_all([perm, role, user])
        db_session.flush()
        return user

    def test_generate_statement_with_entries(self, db_session):
        """Test statement with ledger entries in range."""
        customer = self._create_customer(db_session, debt=Decimal("500"))
        user = self._create_user(db_session)

        now = datetime.now()
        # Create ledger entries
        e1 = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("300"),
            balance_after=Decimal("300"),
            user_id=user.id,
            timestamp=now - timedelta(days=5),
            reference_doc="SALE-001",
        )
        e2 = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="PAYMENT",
            amount=Decimal("-100"),
            balance_after=Decimal("200"),
            user_id=user.id,
            timestamp=now - timedelta(days=3),
            reference_doc="PAY-001",
        )
        e3 = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("300"),
            balance_after=Decimal("500"),
            user_id=user.id,
            timestamp=now - timedelta(days=1),
            reference_doc="SALE-002",
        )
        db_session.add_all([e1, e2, e3])
        db_session.flush()

        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            result = StatementService.generate_statement(
                customer_id=customer.id,
                date_from=now - timedelta(days=10),
                date_to=now,
            )

        assert result["customer"]["name"] == "Test Customer"
        assert len(result["entries"]) == 3
        assert result["opening_balance"] == Decimal("0")  # 300 - 300
        assert result["closing_balance"] == Decimal("500")
        assert result["total_debit"] == Decimal("600")  # 300 + 300
        assert result["total_credit"] == Decimal("100")

    def test_generate_statement_empty_period_no_prior(self, db_session):
        """Test statement with no entries and no prior history gives zero balance."""
        customer = self._create_customer(db_session, debt=Decimal("500"))

        now = datetime.now()

        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            result = StatementService.generate_statement(
                customer_id=customer.id,
                date_from=now - timedelta(days=10),
                date_to=now,
            )

        assert len(result["entries"]) == 0
        # No prior entries, so opening and closing should be 0
        assert result["opening_balance"] == Decimal("0")
        assert result["closing_balance"] == Decimal("0")

    def test_generate_statement_empty_period_with_prior(self, db_session):
        """Test statement with no entries in range but prior history uses last known balance."""
        customer = self._create_customer(db_session, debt=Decimal("500"))
        user = self._create_user(db_session)

        now = datetime.now()

        # Entry BEFORE the statement period
        e_prior = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("250"),
            balance_after=Decimal("250"),
            user_id=user.id,
            timestamp=now - timedelta(days=30),
            reference_doc="SALE-OLD",
        )
        db_session.add(e_prior)
        db_session.flush()

        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            result = StatementService.generate_statement(
                customer_id=customer.id,
                date_from=now - timedelta(days=5),
                date_to=now,
            )

        assert len(result["entries"]) == 0
        # Should use last known balance before period
        assert result["opening_balance"] == Decimal("250")
        assert result["closing_balance"] == Decimal("250")

    def test_generate_statement_invalid_customer(self, db_session):
        """Test that invalid customer ID raises ValueError."""
        import pytest

        with pytest.raises(ValueError, match="not found"):
            StatementService.generate_statement(
                customer_id=99999,
                date_from=datetime.now() - timedelta(days=10),
                date_to=datetime.now(),
            )

    def test_issue_907_past_period_without_entries_uses_balance_before_period(self, db_session):
        """With an entry after period_to and none inside, opening and closing come from before period (#907)."""
        from cbpos.core.services.customer_credit_service import CustomerCreditService
        from cbpos.core.services.statement_receipt_builder import StatementReceiptBuilder

        customer = self._create_customer(db_session, debt=Decimal("750.00"))
        user = self._create_user(db_session)
        now = datetime.now()

        # Prior entry: 40 days ago (+250)
        e_prior = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("250.00"),
            balance_after=Decimal("250.00"),
            user_id=user.id,
            timestamp=now - timedelta(days=40),
            reference_doc="SALE-OLD",
        )
        # Future entry: today (+500, making total current debt 750)
        e_future = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("500.00"),
            balance_after=Decimal("750.00"),
            user_id=user.id,
            timestamp=now,
            reference_doc="SALE-NEW",
        )
        db_session.add_all([e_prior, e_future])
        db_session.flush()

        period_from = now - timedelta(days=30)
        period_to = now - timedelta(days=10)

        # 1. CustomerCreditService.balance_at
        assert CustomerCreditService.balance_at(customer.id, period_from) == Decimal("250.00")
        assert CustomerCreditService.balance_at(customer.id, period_to) == Decimal("250.00")
        assert CustomerCreditService.balance_at(customer.id, now + timedelta(days=1)) == Decimal("750.00")

        # 2. Thermal statement builder
        commands = StatementReceiptBuilder.build_customer_statement(
            customer=customer,
            entries=[],
            period_from=period_from,
            period_to=period_to,
        )
        texts = [c["val"] for c in commands if c.get("type") == "text"]
        full_text = "\n".join(texts)

        # Must show 250.00, NOT today's 750.00
        assert "750" not in full_text
        assert "250.00" in full_text

    def test_issue_1116_d04_statement_tie_break_yesterday_closing_equals_today_opening(self, db_session):
        """D04: Yesterday's closing and today's opening both equal 75 when entries share timestamp."""
        customer = self._create_customer(db_session, debt=Decimal("75.00"))
        user = self._create_user(db_session)
        today = datetime.now().date()
        yesterday = today - timedelta(days=1)
        shared_ts = datetime.combine(yesterday, datetime.min.time()).replace(hour=15)

        e_sale = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="SALE",
            amount=Decimal("100.00"),
            balance_after=Decimal("100.00"),
            user_id=user.id,
            timestamp=shared_ts,
            reference_doc="SALE-Y-1",
        )
        db_session.add(e_sale)
        db_session.flush()
        e_pmt = CustomerLedgerEntry(
            customer_id=customer.id,
            entry_type="PAYMENT",
            amount=Decimal("-25.00"),
            balance_after=Decimal("75.00"),
            user_id=user.id,
            timestamp=shared_ts,
            reference_doc="PMT-Y-1",
        )
        db_session.add(e_pmt)
        db_session.commit()

        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            stmt_yesterday = StatementService.generate_statement(customer.id, yesterday, yesterday)
            stmt_today = StatementService.generate_statement(customer.id, today, today)

        assert stmt_yesterday["closing_balance"] == Decimal("75.00")
        assert stmt_today["opening_balance"] == Decimal("75.00")
        assert stmt_today["closing_balance"] == Decimal("75.00")

    def test_issue_1116_w13_classified_statement_rows_match_thermal_output(self, db_session):
        """W13: Visible and thermal statement outputs share identical classified totals."""
        customer = self._create_customer(db_session, debt=Decimal("370.00"))
        user = self._create_user(db_session)
        now = datetime.now()

        entries = [
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("500.00"),
                balance_after=Decimal("500.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=4),
                reference_doc="INV-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="PAYMENT",
                amount=Decimal("-100.00"),
                balance_after=Decimal("400.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=3),
                reference_doc="PMT-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="ADJUSTMENT",
                amount=Decimal("20.00"),
                balance_after=Decimal("420.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=2),
                reference_doc="ADJ-PLUS",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="REFUND",
                amount=Decimal("-30.00"),
                balance_after=Decimal("390.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=1),
                reference_doc="REF-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="VOID",
                amount=Decimal("-20.00"),
                balance_after=Decimal("370.00"),
                user_id=user.id,
                timestamp=now,
                reference_doc="VOID-1",
            ),
        ]
        db_session.add_all(entries)
        db_session.commit()

        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            stmt = StatementService.generate_statement(customer.id, (now - timedelta(days=5)).date(), now.date())
            assert stmt["opening_balance"] == Decimal("0.00")
            assert stmt["total_sales"] == Decimal("500.00")
            assert stmt["total_payments"] == Decimal("100.00")
            assert stmt["net_adjustments"] == Decimal("-30.00")
            assert stmt["closing_balance"] == Decimal("370.00")

            commands = StatementService.build_thermal_commands(stmt)
            full_text = "\n".join(c["val"] for c in commands if c.get("type") == "text")
            assert "500.00" in full_text
            assert "100.00" in full_text
            assert "30.00" in full_text
            assert "370.00" in full_text
            assert "520.00" not in full_text
            assert "150.00" not in full_text

    def test_issue_1116_w15_get_first_entry_date_supports_six_year_old_entry(self, db_session):
        """W15: All-Time start date is derived from the first ledger entry even if 6 years old."""
        customer = self._create_customer(db_session, debt=Decimal("100.00"))
        user = self._create_user(db_session)
        six_years_ago = datetime.now().date().replace(year=datetime.now().year - 6)
        db_session.add(
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("100.00"),
                balance_after=Decimal("100.00"),
                user_id=user.id,
                timestamp=datetime.combine(six_years_ago, datetime.min.time()).replace(hour=9),
                reference_doc="INV-6YR",
            )
        )
        db_session.commit()

        assert StatementService.get_first_entry_date(customer.id) == six_years_ago

    def test_issue_1116_build_thermal_commands_mixed_date_and_exclusive_midnight(self, db_session):
        """build_thermal_commands treats exclusive midnight period_to with plain date period_from as inclusive prior day."""
        from datetime import date

        customer = self._create_customer(db_session, debt=Decimal("0.00"))
        stmt = {
            "customer": {"id": customer.id, "name": customer.name, "phone": customer.phone},
            "period_from": date(2027, 1, 1),
            "period_to": datetime(2027, 1, 6, 0, 0),
            "opening_balance": Decimal("0.00"),
            "closing_balance": Decimal("0.00"),
            "total_sales": Decimal("0.00"),
            "total_payments": Decimal("0.00"),
            "net_adjustments": Decimal("0.00"),
            "entries": [],
        }
        commands = StatementService.build_thermal_commands(stmt)
        full_text = "\n".join(c["val"] for c in commands if c.get("type") == "text")
        assert "2027-01-01" in full_text
        assert "2027-01-05" in full_text
        assert "2027-01-06" not in full_text

    def test_issue_1116_w13_statement_receipt_builder_matches_classified_statement(self, db_session):
        """W13: StatementReceiptBuilder and ReceiptBuilder emit identical classified totals as StatementService."""
        from cbpos.core.services.receipt_builder import ReceiptBuilder
        from cbpos.core.services.statement_receipt_builder import StatementReceiptBuilder

        customer = self._create_customer(db_session, debt=Decimal("370.00"))
        user = self._create_user(db_session)
        now = datetime.now()

        entries = [
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="SALE",
                amount=Decimal("500.00"),
                balance_after=Decimal("500.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=4),
                reference_doc="INV-W13-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="PAYMENT",
                amount=Decimal("-100.00"),
                balance_after=Decimal("400.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=3),
                reference_doc="PMT-W13-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="ADJUSTMENT",
                amount=Decimal("20.00"),
                balance_after=Decimal("420.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=2),
                reference_doc="ADJ-W13-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="REFUND",
                amount=Decimal("-30.00"),
                balance_after=Decimal("390.00"),
                user_id=user.id,
                timestamp=now - timedelta(days=1),
                reference_doc="REF-W13-1",
            ),
            CustomerLedgerEntry(
                customer_id=customer.id,
                entry_type="VOID",
                amount=Decimal("-20.00"),
                balance_after=Decimal("370.00"),
                user_id=user.id,
                timestamp=now,
                reference_doc="VOID-W13-1",
            ),
        ]
        db_session.add_all(entries)
        db_session.commit()

        period_from = now - timedelta(days=5)
        period_to = now
        with patch("cbpos.core.services.statement_service.ConfigService") as mock_config:
            mock_config.get.return_value = "Test Shop"
            stmt = StatementService.generate_statement(customer.id, period_from.date(), period_to.date())
            cmds_service = StatementService.build_thermal_commands(stmt)
            cmds_builder = StatementReceiptBuilder.build_customer_statement(customer, entries, period_from, period_to)
            cmds_facade = ReceiptBuilder.build_customer_statement(customer, entries, period_from, period_to)

        text_service = "\n".join(c["val"] for c in cmds_service if c.get("type") == "text")
        text_builder = "\n".join(c["val"] for c in cmds_builder if c.get("type") == "text")
        text_facade = "\n".join(c["val"] for c in cmds_facade if c.get("type") == "text")

        assert text_builder == text_service
        assert text_facade == text_service
        for expected in ("0.00", "500.00", "100.00", "-30.00", "370.00"):
            assert expected in text_builder
        assert "520.00" not in text_builder
        assert "150.00" not in text_builder
