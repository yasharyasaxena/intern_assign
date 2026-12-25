import os
import unittest
from datetime import UTC, date, datetime
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.cli.simulate_inbox import parse_args, plan, run
from app.email import simulation
from app.email.inbound import processing
from app.models import ActivityLog, Base, Customer, EmailMessage, Invoice, InvoiceStatus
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
        engine = create_engine(make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg"))
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            # Schema and fixture data are rolled back when the outer connection closes.
            schema = "simulation_" + uuid4().hex
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            Base.metadata.create_all(conn)
            with (
                patch.object(simulation, "require_simulation"),
                patch.object(processing, "get_engine", return_value=conn),
                patch.object(processing, "_retrieve", side_effect=AssertionError("network retrieval")),
                patch("app.email.outbound.jobs._send", side_effect=AssertionError("network send")),
            ):
                with Session(conn) as session, session.begin():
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
                processing.tick()
                with Session(conn) as session:
                    self.assertEqual(list(session.scalars(select(Invoice.status).order_by(Invoice.invoice_no))),
                                     [InvoiceStatus.PROMISED, InvoiceStatus.READY])
                    self.assertEqual(_health_snapshot(session, datetime.now(UTC))["pendingReplies"], 0)
                    self.assertIn("REPLY_APPLIED", session.scalars(select(ActivityLog.event_type)))
                    message = session.scalar(select(EmailMessage).where(EmailMessage.direction == "INBOUND"))
                    self.assertEqual(message.body, "Will pay tomorrow.")
                    self.assertEqual(message.provider, "simulation")
