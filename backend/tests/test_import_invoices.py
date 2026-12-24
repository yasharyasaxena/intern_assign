import csv
import io
import os
import unittest
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from app.cli.import_invoices import _read_csv, import_invoices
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
            from app.core.database import get_engine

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

    def test_mixed_reply_preserves_remaining_promise_after_payment(self) -> None:
        from app.services.lifecycle import Conflict
        from app.services.replies import apply_reply
        from app.services.promises import expire_promises
        from app.services.reviews import resolve
        from app.models import PaymentAllocation, PaymentPromise, ReviewTask

        import_invoices(FIXTURE, self.engine)
        now = datetime(2026, 12, 22, 10, tzinfo=UTC)
        with Session(self.engine) as session, session.begin():
            invoice = session.scalar(select(Invoice).where(Invoice.invoice_no == "INV-121"))
            invoice.status = InvoiceStatus.CHASING
            message = EmailMessage(
                direction="INBOUND", customer_id=invoice.customer_id,
                sender="controlled@sender.example", recipients=["agent@inbox.example"],
                subject="Payment update", body="Paid INR 200000. Balance by month end.",
                occurred_at=now,
            )
            session.add(message)
            session.flush()
            apply_reply(session, message, {
                "claimed_amount": "200000",
                "invoices": [
                    {"invoice_no": "INV-121", "intent": "payment_claim"},
                    {"invoice_no": "INV-121", "intent": "promise_to_pay",
                     "promises": [{"amount": "remaining", "date": "2026-12-31"}]},
                ],
            })
            self.assertEqual(invoice.status, InvoiceStatus.PAYMENT_REVIEW)
            self.assertEqual(invoice.paid_amount_inr, Decimal("0"))
            task_id = session.scalar(select(ReviewTask.id))
            invoice_id = invoice.id

        decision = SimpleNamespace(action="confirm_payment", note=None, amount=None, allocations=None)
        with Session(self.engine) as session, session.begin():
            resolve(session, task_id, decision, now)
            invoice = session.get(Invoice, invoice_id)
            self.assertEqual(invoice.status, InvoiceStatus.PROMISED)
            self.assertEqual(invoice.paid_amount_inr, Decimal("200000"))
            promise = session.scalar(select(PaymentPromise))
            self.assertEqual(promise.status, "ACTIVE")
            self.assertEqual(promise.amount_inr, Decimal("170900"))
            self.assertEqual(session.scalar(select(func.count(PaymentAllocation.id))), 1)

        with Session(self.engine) as session, self.assertRaises(Conflict):
            resolve(session, task_id, decision, now)

        expire_promises(datetime(2027, 1, 1, 0, tzinfo=UTC))
        with Session(self.engine) as session:
            self.assertEqual(session.get(Invoice, invoice_id).status, InvoiceStatus.PROMISE_OVERDUE)
            task = session.scalar(select(ReviewTask).where(ReviewTask.status == "OPEN"))
            self.assertEqual(task.kind, "PROMISE_OVERDUE")

    def test_inbound_event_replay_does_not_duplicate_dispute(self) -> None:
        from app.email.inbound.receiving import _persist_webhook
        from app.email.inbound.processing import tick
        from app.models import Dispute, InboundEvent, ReplyAnalysis

        import_invoices(FIXTURE, self.engine)
        token = "9a0b45ec109843a4abcadc6e8b3eca32"
        recipient = f"invoice-{token}@incoming.controlled.site"
        with Session(self.engine) as session, session.begin():
            invoice = session.scalar(select(Invoice).where(Invoice.invoice_no == "INV-103"))
            invoice.status = InvoiceStatus.CHASING
            invoice.reply_token = token
            invoice_id = invoice.id
        email = {
            "email_id": "verification-email-id",
            "from": "reviewer@controlled.site",
            "to": [recipient],
            "subject": "Received damaged goods",
            "text": "INV-103 is disputed due to damage.",
        }
        result = {
            "invoices": [{"invoice_no": "INV-103", "intent": "dispute",
                          "promises": [], "dispute_reason": "Goods arrived damaged"}],
            "claimed_amount": None,
            "payment_reference": None,
        }
        with (
            patch.dict(os.environ, {
                "TEST_INBOX_MAP": '{"Kaveri Steel Works":"reviewer@controlled.site"}',
                "INBOUND_DOMAIN": "incoming.controlled.site",
            }),
            patch("app.email.inbound.processing._retrieve", return_value=email) as retrieve,
            patch("app.email.inbound.processing.classify_reply", return_value=("test-provider", result)) as classify,
        ):
            _persist_webhook("verification-event-id", email)
            _persist_webhook("verification-event-id", email)
            tick()
            tick()
            self.assertEqual(retrieve.call_count, 1)
            self.assertEqual(classify.call_count, 1)
        with Session(self.engine) as session:
            self.assertEqual(session.get(Invoice, invoice_id).status, InvoiceStatus.DISPUTED)
            self.assertEqual(session.scalar(select(func.count(Dispute.id))), 1)
            self.assertEqual(session.scalar(select(func.count(ReplyAnalysis.id))), 1)
            self.assertEqual(session.scalar(select(func.count(InboundEvent.id))), 1)

    def test_invoice_csv_respects_customer_search_and_status(self) -> None:
        from app.api.invoices import csv_cell, invoice_export

        import_invoices(FIXTURE, self.engine)
        response = invoice_export(q="sharma", status=InvoiceStatus.READY, sort="amount_desc")
        self.assertIn("attachment", response.headers["content-disposition"])
        result = list(csv.DictReader(io.StringIO(response.body.decode("utf-8-sig"))))
        self.assertEqual({row["Invoice"] for row in result}, {"INV-101", "INV-102"})
        self.assertTrue(all(row["Status"] == "READY" for row in result))
        self.assertGreaterEqual(Decimal(result[0]["Outstanding INR"]), Decimal(result[1]["Outstanding INR"]))
        empty = invoice_export(q="sharma", customer="Ganga Fertilisers")
        self.assertEqual(len(empty.body.decode("utf-8-sig").splitlines()), 1)
        self.assertEqual(csv_cell(" =1+1"), "' =1+1")

    def test_invoice_conversation_is_limited_to_linked_messages(self) -> None:
        from app.models import MessageInvoice
        from app.api.invoices import invoice_messages

        import_invoices(FIXTURE, self.engine)
        with Session(self.engine) as session, session.begin():
            invoices = list(session.scalars(select(Invoice).where(
                Invoice.invoice_no.in_(("INV-101", "INV-102")),
            ).order_by(Invoice.invoice_no)))
            targets = [invoice.id for invoice in invoices]
            for index, invoice in enumerate(invoices):
                msg = EmailMessage(
                    customer_id=invoice.customer_id, direction="INBOUND",
                    sender="controlled@sender.example", recipients=["agent@inbox.example"],
                    subject=invoice.invoice_no, body=f"Test reply {index + 1}",
                )
                session.add(msg)
                session.flush()
                session.add(MessageInvoice(message_id=msg.id, invoice_id=invoice.id))
        result = invoice_messages(targets[0])
        self.assertEqual([row["subject"] for row in result["messages"]], ["INV-101"])
