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

    def test_csv_delivery_and_test_inboxes_are_isolated(self) -> None:
        from app.core.config import delivery_config
        from app.email.inbound.matching import _safe_match
        from app.email.outbound.campaign import start_campaign
        from app.email.outbound.jobs import _claim

        with TemporaryDirectory() as directory:
            path = Path(directory) / "contacts.csv"
            path.write_text(
                "customer,contact_name,contact_email,invoice_no,invoice_date,due_date,amount_inr\n"
                "Atlas,Alice,Alice@controlled.site,INV-101,2026-01-01,2026-02-01,100\n"
                "Star,Sam,sam@controlled.site,INV-102,2026-01-01,2026-02-01,200\n",
                encoding="utf-8",
            )
            import_invoices(path, self.engine)
        now = datetime.now(UTC)
        with patch.dict(os.environ, {
            "EMAIL_MODE": "resend", "EMAIL_FROM": "agent@controlled.site",
            "RESEND_API_KEY": "unused", "INBOUND_DOMAIN": "in.controlled.site",
            "PLAYBOOK_PATH": str(FIXTURE.with_name("playbook.json")), "TEST_INBOX_MAP": "",
        }), Session(self.engine) as session, session.begin():
            live = delivery_config()
            with patch.dict(os.environ, {"TEST_INBOX_MAP": '{"Atlas":"test@controlled.site"}'}):
                with self.assertRaisesRegex(ValueError, "Missing controlled inbox mappings for Star"):
                    start_campaign(session, now)
            self.assertEqual(start_campaign(session, now), 2)
            invoice = session.scalar(select(Invoice).where(Invoice.invoice_no == "INV-101"))
            to = [f"invoice-{invoice.reply_token}@in.controlled.site"]

            def match(sender):
                return _safe_match(session, sender, to, {}, "", "Thanks")[0]

            self.assertEqual(match("alice@controlled.site").original, "INV-101")
            self.assertIsNone(match("sam@controlled.site"))
            with patch.dict(os.environ, {"TEST_INBOX_MAP": '{"Atlas":"test@controlled.site"}'}):
                self.assertIsNone(match("alice@controlled.site"))
                self.assertIsNone(match("test@controlled.site"))
                self.assertIsNone(_claim(session, invoice.id, delivery_config(), now))
            dispatch = _claim(session, invoice.id, live, invoice.next_action_at)
            self.assertEqual(dispatch.payload["to"], ["Alice@controlled.site"])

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

    def _shared_payment(self, amount=None):
        from app.models import ReviewTask
        from app.services.replies import apply_reply

        import_invoices(FIXTURE, self.engine)
        with Session(self.engine) as session, session.begin():
            invoices = session.scalars(select(Invoice).where(
                Invoice.invoice_no.in_(["INV-101", "INV-102"])
            ).order_by(Invoice.invoice_no)).all()
            for invoice in invoices:
                invoice.status = InvoiceStatus.CHASING
            message = EmailMessage(
                direction="INBOUND", customer_id=invoices[0].customer_id,
                sender="test@example.org", recipients=["agent@example.org"],
                subject="Payment", body="Paid all invoices", occurred_at=datetime.now(UTC),
            )
            session.add(message)
            session.flush()
            apply_reply(session, message, {
                "claimed_amount": amount,
                "invoices": [{"invoice_no": i.invoice_no, "intent": "payment_claim"} for i in invoices],
            })
            return [(i.id, session.scalar(select(ReviewTask.id).where(
                ReviewTask.invoice_id == i.id))) for i in invoices]

    def test_reject_only_selected_invoice_then_confirm_sibling(self):
        from app.api.reviews import Decision
        from app.models import PaymentClaim
        from app.services.reviews import resolve
        from app.services.workspace import load_workspace

        (first, a), (second, b) = self._shared_payment()
        with Session(self.engine) as session, session.begin():
            resolve(session, b, Decision(action="payment_not_received"))
            self.assertEqual(session.get(Invoice, second).status, InvoiceStatus.CHASING)
            untouched = session.get(Invoice, first)
            self.assertEqual(untouched.status, InvoiceStatus.PAYMENT_REVIEW)
            self.assertIsNone(untouched.next_action_at)
            self.assertEqual(untouched.paid_amount_inr, 0)
            self.assertEqual(session.scalar(select(PaymentClaim.status)), "PENDING")
            self.assertEqual(session.scalars(select(ActivityLog.invoice_id).where(
                ActivityLog.event_type == "REVIEW_RESOLVED")).all(), [second])
        remaining, = load_workspace()["reviews"]
        self.assertEqual(remaining["id"], str(a))
        self.assertEqual([c["invoiceId"] for c in remaining["allocationCandidates"]], [str(first)])
        with Session(self.engine) as session, session.begin():
            resolve(session, a, Decision(action="confirm_payment"))
            self.assertEqual(session.get(Invoice, first).status, InvoiceStatus.PAID)
            self.assertEqual(session.get(Invoice, second).paid_amount_inr, 0)
            self.assertEqual(session.scalar(select(PaymentClaim.status)), "CONFIRMED")

    def test_single_allocation_keeps_other_review_and_prevents_double_credit(self):
        from app.api.reviews import Decision
        from app.models import PaymentClaim
        from app.services.lifecycle import Conflict
        from app.services.reviews import resolve
        from app.services.workspace import load_workspace

        (first, a), (second, b) = self._shared_payment("75090")
        with Session(self.engine) as session, session.begin():
            resolve(session, a, Decision(action="confirm_payment", allocations=[
                {"invoiceId": str(first), "amount": "75090"},
            ]))
            self.assertEqual(session.get(Invoice, second).status, InvoiceStatus.PAYMENT_REVIEW)
        remaining, = load_workspace()["reviews"]
        self.assertTrue(remaining["fullyAllocated"])
        with Session(self.engine) as session, session.begin():
            with self.assertRaises(Conflict):
                resolve(session, b, Decision(action="confirm_payment"))
            resolve(session, b, Decision(action="payment_not_received"))
            self.assertEqual(session.scalar(select(PaymentClaim.status)), "CONFIRMED")
            self.assertEqual(session.get(Invoice, second).paid_amount_inr, 0)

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

    def test_customer_context_is_not_a_list_of_conversation_targets(self):
        import json
        from app.ai.schemas import ClassificationError
        from app.email.inbound.processing import tick
        from app.email.inbound.receiving import _persist_webhook
        from app.models import InboundEvent, MessageInvoice, PaymentClaim, PaymentPromise, ReplyAnalysis

        import_invoices(FIXTURE, self.engine)
        deadline = datetime(2027, 1, 1, tzinfo=UTC)
        with Session(self.engine) as session, session.begin():
            for row in session.scalars(select(Invoice).where(
                Invoice.invoice_no.in_(["INV-101", "INV-102", "INV-103"])
            )):
                row.status = InvoiceStatus.CHASING
                row.next_action_at = deadline
                row.reply_token = row.invoice_no.lower()
        address = "shared@controlled.site"
        config = {
            "INBOUND_DOMAIN": "incoming.controlled.site",
            "TEST_INBOX_MAP": json.dumps({"Sharma Traders": address, "Kaveri Steel Works": address}),
            "LLM_PROVIDER": "ollama",
        }
        first = "Paid INV-102"
        second = "will pay one of the others tomorrow"
        email = {
            "email_id": "mixed", "from": address, "to": ["invoice-inv-101@incoming.controlled.site"],
            "subject": "Re: INV-101", "text": first + " and " + second,
        }
        result = {"statements": [
            {"intent": "payment_claim", "reference_type": "explicit", "evidence": first,
             "invoice_numbers": ["INV-102"], "promises": [], "dispute_reason": None},
            {"intent": "promise_to_pay", "reference_type": "ambiguous", "evidence": second,
             "invoice_numbers": [], "promises": [{"amount": None, "date": "2027-01-02"}],
             "dispute_reason": None},
        ], "claimed_amount": None, "payment_reference": None}
        raw = {**result, "statements": [
            {**part, "scope": scope, "expected_count": None, "excluded_invoice_numbers": [],
             "reference_value": None, "selector_evidence": None}
            for part, scope in zip(result["statements"], ("explicit", "unresolved"), strict=True)
        ]}
        response = {"done": True, "message": {"content": json.dumps(raw)}}
        with (
            patch.dict(os.environ, config),
            patch("app.email.inbound.processing._retrieve", return_value=email) as retrieve,
            patch("app.ai.classifier.build_opener") as opener,
        ):
            opener.return_value.open.side_effect = [
                ClassificationError("Temporary outage"), io.BytesIO(json.dumps(response).encode())
            ]
            _persist_webhook("mixed", email)
            tick()
            with Session(self.engine) as session, session.begin():
                event = session.scalar(select(InboundEvent))
                self.assertEqual(event.attempts, 1)
                self.assertIsNone(session.scalar(select(MessageInvoice)))
                event.available_at = datetime(2020, 1, 1, tzinfo=UTC)
            tick()
            tick()
            self.assertEqual(retrieve.call_count, 1)
            self.assertEqual(opener.return_value.open.call_count, 2)
            request = json.loads(opener.return_value.open.call_args.args[0].data)
            context = json.loads(request["messages"][1]["content"])
            self.assertEqual(context["original_invoice"], "INV-101")
            self.assertEqual([r["invoice_no"] for r in context["invoice_candidates"]], ["INV-101", "INV-102"])
            self.assertEqual(context["invoice_candidates"][0]["invoice_date"], "2026-10-31")
        with Session(self.engine) as session:
            rows = list(session.scalars(select(Invoice).order_by(Invoice.invoice_no).limit(3)))
            self.assertEqual([i.status for i in rows], [
                InvoiceStatus.CHASING, InvoiceStatus.PAYMENT_REVIEW, InvoiceStatus.CHASING,
            ])
            self.assertEqual(rows[0].next_action_at, deadline)
            self.assertEqual(list(session.scalars(select(MessageInvoice.invoice_id))), [rows[1].id])
            self.assertEqual(session.scalar(select(func.count(PaymentClaim.id))), 1)
            self.assertIsNone(session.scalar(select(PaymentPromise)))
            self.assertIsNotNone(session.scalar(select(ActivityLog).where(ActivityLog.event_type == "AMBIGUOUS_REPLY")))
            self.assertEqual(session.scalar(select(ReplyAnalysis)).result["statements"], result["statements"])

    def test_unverified_or_conflicting_invoices_never_reach_classifier(self):
        from app.email.inbound.matching import _safe_match
        import_invoices(FIXTURE, self.engine)
        config = {"INBOUND_DOMAIN": "incoming.site",
                  "TEST_INBOX_MAP": '{"Sharma Traders":"demo@controlled.site","Kaveri Steel Works":"demo@controlled.site"}'}
        with patch.dict(os.environ, config), Session(self.engine) as session, session.begin():
            for row in session.scalars(select(Invoice)):
                row.status = InvoiceStatus.CHASING
                row.reply_token = row.invoice_no.lower()
            for token, body in [
                ("inv-101", "Already paid INV-999"), ("inv-101", "Paid INV-101 and INV-103"),
                ("inv-101", "Paid inv103"), ("missing", "Paid INV-101"),
            ]:
                match, reason = _safe_match(session, "demo@controlled.site",
                    [f"invoice-{token}@incoming.site"], {}, "", body)
                self.assertIsNone(match)
                self.assertTrue(reason)
