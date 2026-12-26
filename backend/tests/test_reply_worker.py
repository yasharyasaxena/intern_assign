import os
import unittest
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.email.inbound import processing
from app.email.outbound.jobs import verified_reply_pending
from app.models import Base, Customer, InboundEvent, Invoice, InvoiceStatus
from app.services.operations import dismiss_inbound


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for PostgreSQL")
class ReplyWorkerLeaseTests(unittest.TestCase):
    def setUp(self):
        url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg")
        admin = create_engine(url)
        self.addCleanup(admin.dispose)
        schema = "reply_workers_" + uuid4().hex
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

        self.addCleanup(drop_schema)
        self.engine = create_engine(url.update_query_dict({"options": f"-csearch_path={schema}"}))
        self.addCleanup(self.engine.dispose)
        Base.metadata.create_all(self.engine)

    def test_expired_claim_releases_stale_worker_and_preserves_customer_order(self):
        now = datetime.now(UTC)
        with Session(self.engine) as session, session.begin():
            customers = [Customer(name=f"Customer {i}", contact_name="Test", contact_email="a@example.org")
                         for i in range(2)]
            session.add_all(customers)
            session.flush()
            events = [
                InboundEvent(
                    provider="resend", provider_event_id=str(index), payload={"email_id": str(index)},
                    received_at=now + timedelta(seconds=index), available_at=now,
                    stage="MATCHED", verified_customer_id=customers[customer].id,
                ) for index, customer in enumerate((0, 0, 1))
            ]
            session.add_all(events)
            session.flush()
            first, second, unrelated = (event.id for event in events)

        now += timedelta(seconds=3)
        with Session(self.engine) as one, one.begin():
            event = processing._claim(one, now)
            self.assertEqual(event.id, first)
            stale_token = event.claim_token
            with Session(self.engine) as two, two.begin():
                other = processing._claim(two, now)
                self.assertEqual(other.id, unrelated)
                processing._complete(other, now)

        after_expiry = now + processing.LEASE + timedelta(seconds=1)
        with Session(self.engine) as session, session.begin():
            self.assertIsNone(processing._claim(session, after_expiry))
            event = session.get(InboundEvent, first)
            self.assertEqual(event.stage, "RETRY")
            self.assertEqual(event.stage_attempts, 1)
            self.assertIsNone(processing._owned(session, first, stale_token))
            self.assertIsNone(processing._claim(session, after_expiry))

        with Session(self.engine) as session, session.begin():
            event = processing._claim(session, after_expiry + timedelta(seconds=16))
            self.assertEqual(event.id, first)
            self.assertNotEqual(event.claim_token, stale_token)
            processing._complete(event, after_expiry + timedelta(seconds=16))
            self.assertEqual(processing._claim(session, after_expiry + timedelta(seconds=16)).id, second)

    def test_oversized_verified_email_holds_customer_until_dismissed(self):
        now = datetime.now(UTC)
        with Session(self.engine) as session, session.begin():
            customer = Customer(name="Customer", contact_name="Test", contact_email="reply@example.org")
            session.add(customer)
            session.flush()
            invoice = Invoice(
                customer_id=customer.id, invoice_no="INV-101", amount_inr=100,
                invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
                status=InvoiceStatus.CHASING, reply_token="first",
            )
            session.add(invoice)
            session.add_all([
                InboundEvent(
                    provider="resend", provider_event_id=email_id, payload={"email_id": email_id},
                    received_at=now + timedelta(seconds=index),
                    available_at=now,
                ) for index, email_id in enumerate(("oversized", "normal"))
            ])

        def email(email_id):
            content = (
                "<p>Will pay tomorrow.</p><!--" + "x" * 200000 + "--><p>Correction. Already paid.</p>"
                if email_id == "oversized" else "<p>Thanks.</p>"
            )
            return {"html": content, "from": "reply@controlled.site", "to": ["invoice-first@incoming.example.org"]}

        with (
            patch.dict(os.environ, {
                "INBOUND_DOMAIN": "incoming.example.org",
                "TEST_INBOX_MAP": '{"Customer":"reply@controlled.site"}',
            }),
            patch.object(processing, "get_engine", return_value=self.engine),
            patch.object(processing, "_retrieve", side_effect=email),
            patch.object(processing, "classify_reply", return_value=("mock", {
                "invoices": [], "claimed_amount": None, "payment_reference": None,
            })) as classifier,
        ):
            processing.tick()
            processing.tick()
            classifier.assert_not_called()
            with Session(self.engine) as session, session.begin():
                first, second = session.scalars(select(InboundEvent).order_by(InboundEvent.id))
                invoice = session.scalar(select(Invoice))
                self.assertEqual(first.stage, "FAILED")
                self.assertIn("input limit", first.last_error)
                self.assertEqual(second.stage, "MATCHED")
                self.assertTrue(verified_reply_pending(session, invoice))
                dismiss_inbound(session, first.id, datetime.now(UTC))
            processing.tick()
            classifier.assert_called_once()
            with Session(self.engine) as session:
                self.assertFalse(verified_reply_pending(session, session.scalar(select(Invoice))))
