import os
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.import_invoices import _read_csv, import_invoices
from app.models import (
    ActivityLog,
    Customer,
    EmailMessage,
    FollowupCycle,
    Invoice,
    InvoiceStatus,
    OutboundJob,
)
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

BACKEND = Path(__file__).resolve().parents[1]
FIXTURE = (
    BACKEND.parent
    / "followup-agent-assignment"
    / "followup-agent-assignment"
    / "invoices.csv"
)
if not FIXTURE.is_file():
    FIXTURE = Path("/data/invoices.csv")
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


class CsvTests(unittest.TestCase):
    def test_fixture(self) -> None:
        rows, customers = _read_csv(FIXTURE)
        self.assertEqual(len(customers), 20)
        self.assertEqual(len(rows), 43)
        self.assertEqual(sum(row.amount_inr for row in rows), Decimal("9888360.00"))
        sharma = {row.invoice_no for row in rows if row.customer == "Sharma Traders"}
        self.assertEqual(sharma, {"INV-101", "INV-102"})

    def test_malformed_amount_and_duplicate_invoice_are_rejected(self) -> None:
        fixture = FIXTURE.read_text(encoding="utf-8")
        for data, message in [
            (fixture.replace(",75090", ",75090.001", 1), "amount_inr"),
            (
                fixture + "\n" + fixture.splitlines()[1] + "\n",
                "duplicate invoice number",
            ),
        ]:
            with self.subTest(message=message), TemporaryDirectory() as directory:
                invalid = Path(directory) / "invalid.csv"
                invalid.write_text(data, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    _read_csv(invalid)


@unittest.skipUnless(
    TEST_DATABASE_URL, "Set TEST_DATABASE_URL to run PostgreSQL integration tests"
)
class PostgresImportTests(unittest.TestCase):
    def setUp(self) -> None:
        url = make_url(TEST_DATABASE_URL).set(drivername="postgresql+psycopg")
        schema = f"test_invoices_{uuid4().hex}"
        admin = create_engine(url)
        self.addCleanup(admin.dispose)
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))

        def drop_schema() -> None:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

        self.addCleanup(drop_schema)
        options = f"{url.query.get('options', '')} -csearch_path={schema}".strip()
        test_url = url.update_query_dict({"options": options})
        self.engine = create_engine(test_url)
        self.addCleanup(self.engine.dispose)
        previous_url = os.environ.get("DATABASE_URL")

        def restore_url() -> None:
            from app.db import get_engine

            get_engine().dispose()
            get_engine.cache_clear()
            if previous_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_url

        os.environ["DATABASE_URL"] = test_url.render_as_string(hide_password=False)
        self.addCleanup(restore_url)
        self.config = Config(str(BACKEND / "alembic.ini"))
        command.upgrade(self.config, "head")

    def test_import_is_idempotent_and_does_not_start_chasing(self) -> None:
        result = import_invoices(FIXTURE, self.engine)
        self.assertEqual((result.customers_created, result.invoices_created), (20, 43))
        self.assertEqual(result.total_amount_inr, Decimal("9888360.00"))
        with Session(self.engine) as session, session.begin():
            invoices = session.scalars(
                select(Invoice).order_by(Invoice.invoice_no)
            ).all()
            self.assertEqual(len(invoices), 43)
            self.assertEqual(
                sum(invoice.amount_inr for invoice in invoices), Decimal("9888360.00")
            )
            self.assertTrue(
                all(invoice.status == InvoiceStatus.READY for invoice in invoices)
            )
            self.assertTrue(
                all(invoice.chasing_started_at is None for invoice in invoices)
            )
            self.assertTrue(all(invoice.next_action_at is None for invoice in invoices))
            self.assertEqual(invoices[0].customer_id, invoices[1].customer_id)
            invoices[0].status = InvoiceStatus.CHASING
            invoices[0].chase_cycle = 1
            invoices[0].chasing_started_at = datetime(2026, 12, 22, tzinfo=UTC)
            invoices[0].next_action_at = invoices[0].chasing_started_at
            session.add(
                FollowupCycle(
                    invoice_id=invoices[0].id,
                    cycle_number=invoices[0].chase_cycle,
                    started_at=invoices[0].chasing_started_at,
                )
            )

        repeated = import_invoices(FIXTURE, self.engine)
        self.assertEqual(
            (repeated.customers_created, repeated.invoices_created), (0, 0)
        )
        with Session(self.engine) as session:
            self.assertEqual(session.scalar(select(func.count(Customer.id))), 20)
            self.assertEqual(session.scalar(select(func.count(ActivityLog.id))), 43)
            self.assertEqual(session.scalar(select(func.count(EmailMessage.id))), 0)
            self.assertEqual(session.scalar(select(func.count(OutboundJob.id))), 0)
            started = session.scalars(
                select(Invoice).where(Invoice.invoice_no == "INV-101")
            ).one()
            self.assertEqual(started.status, InvoiceStatus.CHASING)
            self.assertEqual(started.chase_cycle, 1)

    def test_conflict_rolls_back_new_records(self) -> None:
        import_invoices(FIXTURE, self.engine)
        fixture = FIXTURE.read_text(encoding="utf-8").replace(",75090", ",75091", 1)
        new_invoice = (
            "New Customer,Test,test@example.com,INV-001,2026-01-01,2026-02-01,250.75"
        )
        with TemporaryDirectory() as directory:
            conflict = Path(directory) / "conflict.csv"
            conflict.write_text(fixture + "\n" + new_invoice + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "existing invoice INV-101"):
                import_invoices(conflict, self.engine)
        with Session(self.engine) as session:
            self.assertEqual(session.scalar(select(func.count(Customer.id))), 20)
            self.assertEqual(session.scalar(select(func.count(Invoice.id))), 43)
            self.assertEqual(session.scalar(select(func.count(ActivityLog.id))), 43)
