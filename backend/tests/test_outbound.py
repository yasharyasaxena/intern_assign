import io
import json
import os
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from uuid import uuid4

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.models import Base, Customer, InboundEvent, Invoice, InvoiceStatus, ReviewTask
from app.core.config import DeliveryConfig, get_inbox_map
from app.email.outbound.campaign import set_paused, start_campaign
from app.email.outbound.delivery import DeliveryError, Dispatch, _send
from app.email.outbound.jobs import _claim, _eligible, _finish
from app.email.outbound.playbook import Playbook


def playbook() -> Playbook:
    root = Path(__file__).resolve().parents[2]
    fixture = root / "followup-agent-assignment" / "followup-agent-assignment" / "playbook.json"
    return Playbook.load(fixture if fixture.is_file() else Path("/data/playbook.json"), 60, 1)


class PlaybookTests(unittest.TestCase):
    def test_original_sequence_and_resumed_gaps(self) -> None:
        plan = playbook()
        self.assertEqual([step.day for step in plan.steps], [0, 3, 7])
        self.assertEqual([plan.gap_after(step) for step in range(4)], [0, 180, 240, 60])
        self.assertEqual(Playbook.from_snapshot(plan.snapshot()), plan)

    def test_playbook_rejects_unknown_format_field(self) -> None:
        raw = playbook().snapshot()
        raw["steps"][0]["body"] = "{invoice_no.__class__}"
        with self.assertRaisesRegex(ValueError, "unsupported template field"):
            Playbook.parse(raw, 60, 1)

    def test_playbook_rejects_nonascending_days(self) -> None:
        raw = playbook().snapshot()
        raw["steps"][1]["day"] = 0
        with self.assertRaisesRegex(ValueError, "strictly increase"):
            Playbook.parse(raw, 60, 1)


class DeliveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = DeliveryConfig(
            "sender@controlled.site", "receiving.controlled.site", "fake-api-key",
            {"Fixture Customer": "test@controlled.site"}, 100, 2, playbook(),
        )
        self.dispatch = Dispatch(1, 1, 1, "followup:fixture:1:1", {
            "from": self.config.sender, "to": ["test@controlled.site"],
            "reply_to": ["invoice-test@receiving.controlled.site"],
            "subject": "Reminder INV-101", "text": "Overdue invoice INV-101",
        })

    def test_declines_placeholder_recipients(self) -> None:
        with patch.dict(os.environ, {"TEST_INBOX_MAP": '{"Fixture Customer": "x@example.com"}'}):
            with self.assertRaisesRegex(ValueError, "controlled"):
                get_inbox_map()

    @patch("app.email.outbound.delivery.build_opener")
    def test_resend_request_contains_stable_idempotency_and_reply_to(self, opener) -> None:
        opener.return_value.open.return_value = io.BytesIO(b'{"id":"resend-email-id"}')
        self.assertEqual(_send(self.config, self.dispatch), "resend-email-id")
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.resend.com/emails")
        self.assertEqual(request.get_header("Idempotency-key"), self.dispatch.idempotency_key)
        self.assertEqual(request.get_header("User-agent"), "followup-agent/1.0")
        self.assertEqual(json.loads(request.data), self.dispatch.payload)

    @patch("app.email.outbound.delivery.build_opener")
    def test_resend_rate_limit_schedules_a_retry(self, opener) -> None:
        opener.return_value.open.side_effect = HTTPError(
            "https://api.resend.com/emails", 429, "rate limit", {"Retry-After": "7"}, None,
        )
        with self.assertRaises(DeliveryError) as caught:
            _send(self.config, self.dispatch)
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(caught.exception.retry_after, 7)

    @patch("app.email.outbound.delivery.build_opener")
    def test_resend_rejection_exposes_reason_without_secrets(self, opener) -> None:
        body = json.dumps({
            "name": "validation_error",
            "message": "This sender cannot email test@controlled.site with fake-api-key.",
        }).encode()
        opener.return_value.open.side_effect = HTTPError(
            "https://api.resend.com/emails", 403, "forbidden",
            {"Content-Type": "application/json"}, io.BytesIO(body),
        )
        with self.assertRaises(DeliveryError) as caught:
            _send(self.config, self.dispatch)
        error = str(caught.exception)
        self.assertIn("validation_error", error)
        self.assertIn("This sender cannot email [email]", error)
        self.assertNotIn("fake-api-key", error)
        self.assertFalse(caught.exception.retryable)

    @patch("app.email.outbound.delivery.build_opener")
    def test_html_rejection_does_not_expose_raw_body(self, opener) -> None:
        opener.return_value.open.side_effect = HTTPError(
            "https://api.resend.com/emails", 403, "forbidden",
            {"Content-Type": "text/html"}, io.BytesIO(b"<html>blocked gateway</html>"),
        )
        with self.assertRaisesRegex(DeliveryError, "HTML error page") as caught:
            _send(self.config, self.dispatch)
        self.assertNotIn("blocked gateway", str(caught.exception))

    @patch("app.email.outbound.delivery.build_opener")
    def test_gateway_rejection_includes_client_error_code(self, opener) -> None:
        opener.return_value.open.side_effect = HTTPError(
            "https://api.resend.com/emails", 403, "forbidden",
            {"Content-Type": "text/plain"}, io.BytesIO(b"error code: 1010"),
        )
        with self.assertRaisesRegex(DeliveryError, "client rejection code 1010"):
            _send(self.config, self.dispatch)


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for PostgreSQL tests")
class SchedulingTests(unittest.TestCase):
    def test_campaign_lease_pause_reply_priority_and_silence(self) -> None:
        url = make_url(os.environ["TEST_DATABASE_URL"]).set(drivername="postgresql+psycopg")
        schema = f"outbound_test_{uuid4().hex}"
        admin = create_engine(url)
        self.addCleanup(admin.dispose)
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

        self.addCleanup(drop_schema)
        engine = create_engine(url.update_query_dict({"options": f"-csearch_path={schema}"}))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        now = datetime.now(UTC)
        plan = playbook()
        config = DeliveryConfig(
            "sender@controlled.site", "receiving.controlled.site", "unused",
            {"Fixture Customer": "test@controlled.site"}, 100, 2, plan,
        )
        with Session(engine) as session, session.begin():
            customer = Customer(
                name="Fixture Customer", contact_name="Test User", contact_email="test@example.com",
            )
            session.add(customer)
            session.flush()
            invoice = Invoice(
                customer_id=customer.id, invoice_no="INV-TEST", amount_inr=100,
                invoice_date=date(2026, 1, 1), due_date=date(2026, 2, 1),
            )
            session.add(invoice)
            session.flush()
            invoice_id = invoice.id
            live = replace(config, inboxes={})
            with patch("app.email.outbound.campaign.delivery_config", return_value=live):
                with self.assertRaisesRegex(ValueError, "placeholder contact_email"):
                    start_campaign(session, now)
            customer.contact_email = "customer@controlled.site"
            with patch("app.email.outbound.campaign.delivery_config", return_value=config):
                self.assertEqual(start_campaign(session, now), 1)
                self.assertEqual(start_campaign(session, now), 0)
            self.assertIsNone(_claim(session, invoice_id, live, now))
            self.assertGreater(invoice.next_action_at, now)
            invoice.next_action_at = now

        with Session(engine) as session, session.begin():
            invoice = session.get(Invoice, invoice_id)
            self.assertIsNotNone(invoice.reply_token)
            event = InboundEvent(
                provider="resend", provider_event_id="initial",
                payload={"to": [f"invoice-{invoice.reply_token}@{config.inbound_domain}"]},
                received_at=now,
            )
            session.add(event)
            session.flush()
            self.assertIsNone(_claim(session, invoice_id, config, now))
            event.processed_at = now

        first_time = now + timedelta(seconds=5)
        with Session(engine) as session, session.begin():
            dispatch = _claim(session, invoice_id, config, first_time)
            self.assertIsNotNone(dispatch)
            self.assertEqual(dispatch.payload["to"], ["test@controlled.site"])
            self.assertIsNone(_claim(session, invoice_id, config, first_time))
            set_paused(session, True)
            self.assertFalse(_eligible(session, dispatch, config, first_time))
            set_paused(session, False)
            recovered = _claim(session, invoice_id, config, first_time)
            self.assertEqual(recovered.idempotency_key, dispatch.idempotency_key)
            _finish(session, recovered, plan, first_time, "id-1", None)

        for step, offset in [(2, 180), (3, 420)]:
            at = now + timedelta(seconds=offset)
            with Session(engine) as session, session.begin():
                dispatch = _claim(session, invoice_id, config, at)
                self.assertIsNotNone(dispatch)
                _finish(session, dispatch, plan, at, f"id-{step}", None)

        with Session(engine) as session, session.begin():
            self.assertIsNone(_claim(session, invoice_id, config, now + timedelta(seconds=480)))
            self.assertEqual(session.get(Invoice, invoice_id).status, InvoiceStatus.NO_REPLY)
            review = session.scalars(select(ReviewTask)).one()
            self.assertEqual(review.kind, "NO_REPLY")
