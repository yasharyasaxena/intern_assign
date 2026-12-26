import os
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.cli.simulate_inbox import parse_args, plan, run
from app.email import simulation
from app.email.inbound import processing
from app.email.outbound.jobs import verified_reply_pending
from app.models import ActivityLog, Base, Customer, EmailMessage, InboundEvent, Invoice, InvoiceStatus, ReplyAnalysis
from app.services.operations import _health_snapshot


class SimulationTests(unittest.TestCase):
    def test_requires_explicit_opt_in_disabled_delivery_and_isolation(self):
        for flag, mode, db in [
            ("1", "resend", "followup_simulation"),
            ("0", "disabled", "followup_simulation"),
            ("1", "disabled", "other"),
        ]:
            with patch.dict(os.environ, INBOX_SIMULATION=flag, EMAIL_MODE=mode):
                session = Mock()
                session.scalar.return_value = db
                with self.assertRaises(ValueError):
                    simulation.configuration(session)

    def test_sample_selection_and_demo(self):
        targets, replies = plan(parse_args(["--all-cases"]), set())
        self.assertEqual(len(targets), 43)
        self.assertEqual(len(replies), 41)
        targets, replies = plan(parse_args(["--scenario", "demo"]), {"INV-105"})
        self.assertEqual(targets - {number for number, _, _ in replies}, {"INV-102"})
        targets, replies = plan(parse_args(["--case", "1", "--case", "1"]), set())
        self.assertEqual(targets, {"INV-101", "INV-102"})
        self.assertEqual(len(replies), 1)

    @unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for PostgreSQL")
    @patch.dict(os.environ, EMAIL_MODE="disabled", INBOX_SIMULATION="1")
    def test_worker_processes_one_reply_without_transport_or_cross_invoice_updates(self):
        url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg")
        admin = create_engine(url)
        self.addCleanup(admin.dispose)
        schema = "simulation_" + uuid4().hex
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))
        def drop_schema():
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        self.addCleanup(drop_schema)
        engine = create_engine(url.update_query_dict({"options": f"-csearch_path={schema}"}))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        promised = (datetime.now(UTC).astimezone(processing.INDIA).date() + timedelta(days=1)).isoformat()
        analysis = {"invoices": [{
            "invoice_no": "INV-101", "intent": "promise_to_pay",
            "promises": [{"date": promised, "amount": None}], "dispute_reason": None,
        }], "claimed_amount": None, "payment_reference": None}
        with (
            patch.object(simulation, "require_simulation"),
            patch.object(processing, "get_engine", return_value=engine),
            patch.object(processing, "_retrieve", side_effect=AssertionError("network retrieval")),
            patch.object(processing, "classify_reply", return_value=("mock", analysis)) as classify,
            patch("app.email.outbound.jobs._send", side_effect=AssertionError("network send")),
        ):
            with Session(engine) as session, session.begin():
                customer = Customer(name="Customer", contact_name="Test", contact_email="a@example.org")
                session.add(customer)
                session.flush()
                for number in ("INV-101", "INV-102"):
                    session.add(Invoice(customer_id=customer.id, invoice_no=number, amount_inr=100,
                                        invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1)))
                args = parse_args(["--invoice", "INV-101", "--reply", "Will pay tomorrow."])
                self.assertEqual(run(session, args), (1, 1))
                self.assertEqual(run(session, args), (0, 0))
                self.assertEqual(_health_snapshot(session, datetime.now(UTC))["pendingReplies"], 1)
            with patch.object(processing, "_apply", side_effect=ValueError("temporary write failure")):
                processing.tick()
            with Session(engine) as session, session.begin():
                event = session.scalar(select(InboundEvent))
                self.assertEqual(event.stage, "RETRY")
                self.assertIsNotNone(session.scalar(select(ReplyAnalysis)))
                self.assertIsNone(event.claim_token)
                event.received_at = datetime.now(UTC) - timedelta(hours=1)
                event.available_at = datetime.now(UTC) - timedelta(seconds=1)
                targets = list(session.scalars(select(Invoice).order_by(Invoice.invoice_no)))
                self.assertTrue(verified_reply_pending(session, targets[0]))
                self.assertFalse(verified_reply_pending(session, targets[1]))
            processing.tick()
            processing.tick()
            classify.assert_called_once()
            with Session(engine) as session:
                self.assertEqual(list(session.scalars(select(Invoice.status).order_by(Invoice.invoice_no))),
                                 [InvoiceStatus.PROMISED, InvoiceStatus.READY])
                self.assertEqual(_health_snapshot(session, datetime.now(UTC))["pendingReplies"], 0)
                self.assertIn("REPLY_APPLIED", session.scalars(select(ActivityLog.event_type)))
                message = session.scalar(select(EmailMessage).where(EmailMessage.direction == "INBOUND"))
                self.assertEqual(message.body, "Will pay tomorrow.")
                self.assertEqual(message.provider, "simulation")
