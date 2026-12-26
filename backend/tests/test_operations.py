import os
import unittest
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from app.email.inbound.processing import MAX_ATTEMPTS
from app.models import (
    ActivityLog,
    Base,
    Customer,
    FollowupCycle,
    InboundEvent,
    Invoice,
    InvoiceStatus,
    OutboundJob,
    WorkerHealth,
)
from app.services.operations import _health_snapshot, dismiss_inbound, retry_inbound
from app.workers.heartbeat import _worker_status, record_worker_health
from app.email.outbound.jobs import retry_job
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema


class HealthTests(unittest.TestCase):
    def test_offline_and_degraded_deadlines(self) -> None:
        now = datetime.now(UTC)
        self.assertEqual(_worker_status(None, now)["state"], "offline")
        health = WorkerHealth(
            id=1,
            last_heartbeat_at=now - timedelta(seconds=46),
            last_error="Email scheduling failed.",
        )
        self.assertEqual(_worker_status(health, now)["state"], "offline")
        health.last_heartbeat_at = now
        self.assertEqual(_worker_status(health, now)["state"], "degraded")
        health.last_error = None
        health.last_cycle_started_at = now - timedelta(minutes=4)
        self.assertEqual(_worker_status(health, now)["state"], "degraded")
        health.last_success_at = health.last_cycle_started_at + timedelta(seconds=1)
        self.assertEqual(_worker_status(health, now)["state"], "online")


@unittest.skipUnless(
    os.environ.get("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL for PostgreSQL tests"
)
class OperationsTests(unittest.TestCase):
    def test_summary_and_retries_preserve_audit_and_durable_worker_state(self) -> None:
        url = make_url(os.environ["TEST_DATABASE_URL"]).set(
            drivername="postgresql+psycopg"
        )
        schema = f"operations_test_{uuid4().hex}"
        admin = create_engine(url)
        self.addCleanup(admin.dispose)
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

        self.addCleanup(drop_schema)
        engine = create_engine(
            url.update_query_dict({"options": f"-csearch_path={schema}"})
        )
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        now = datetime.now(UTC)
        record_worker_health(engine, now, last_success_at=now)
        record_worker_health(engine, now + timedelta(seconds=2))
        record_worker_health(engine, now + timedelta(seconds=1))
        record_worker_health(engine, now, worker_id=2, last_success_at=now)
        with Session(engine) as session, session.begin():
            customer = Customer(
                name="Test", contact_name="Test User", contact_email="test@example.com"
            )
            session.add(customer)
            session.flush()
            invoice = Invoice(
                customer_id=customer.id,
                invoice_no="INV-TEST",
                amount_inr=100,
                invoice_date=date(2026, 1, 1),
                due_date=date(2026, 2, 1),
                chase_cycle=1,
                status=InvoiceStatus.CHASING,
            )
            session.add(invoice)
            session.flush()
            session.add(
                FollowupCycle(invoice_id=invoice.id, cycle_number=1, started_at=now)
            )
            session.flush()
            job = OutboundJob(
                invoice_id=invoice.id,
                chase_cycle=1,
                step=1,
                payload={},
                idempotency_key="test:1",
                status="FAILED",
                last_error="Provider unavailable.",
                created_at=now,
            )
            failed_reply = InboundEvent(
                provider="resend",
                provider_event_id="test-failed",
                payload={"_verified_match": {"ids": [invoice.id]}},
                last_error="Classifier unavailable.",
                stage="FAILED",
                attempts=1,
                verified_customer_id=customer.id,
            )
            pending_reply = InboundEvent(
                provider="resend", provider_event_id="test-pending", payload={}
            )
            session.add_all([job, failed_reply, pending_reply])
            session.flush()
            snapshot = _health_snapshot(session, now + timedelta(seconds=2))
            self.assertEqual(
                snapshot["worker"]["lastHeartbeat"],
                (now + timedelta(seconds=2)).isoformat(),
            )
            self.assertEqual(snapshot["worker"]["lastSuccess"], now.isoformat())
            self.assertEqual(snapshot["replyWorker"]["lastSuccess"], now.isoformat())
            self.assertEqual(snapshot["pendingReplies"], 1)
            self.assertEqual(snapshot["failedInbound"], 1)
            self.assertEqual(snapshot["failedOutbound"], 1)
            self.assertTrue(all(item["retryable"] for item in snapshot["failedJobs"]))
            inbound = next(item for item in snapshot["failedJobs"] if item["direction"] == "inbound")
            self.assertEqual(inbound["affectedInvoices"], [invoice.invoice_no])
            self.assertTrue(inbound["dismissible"])

            retry_job(session, job.id, now)
            retry_inbound(session, failed_reply.id, now)
            with self.assertRaisesRegex(ValueError, "exhausted"):
                retry_inbound(session, failed_reply.id, now)
            snapshot = _health_snapshot(session, now)
            self.assertEqual(snapshot["failedJobs"], [])
            self.assertEqual(snapshot["pendingReplies"], 2)
            replies = session.scalars(
                select(ActivityLog).where(
                    ActivityLog.event_type == "REPLY_RETRY_REQUESTED",
                )
            ).all()
            self.assertEqual(len(replies), 1)
            self.assertEqual(
                replies[0].details["previous_error"], "Classifier unavailable."
            )
            failed_reply.stage = "FAILED"
            dismiss_inbound(session, failed_reply.id, now)
            self.assertEqual(failed_reply.stage, "DISMISSED")
            self.assertEqual(failed_reply.processed_at, now)
            audit = session.scalar(select(ActivityLog).where(
                ActivityLog.event_type == "REPLY_FAILURE_DISMISSED",
            ))
            self.assertEqual(audit.details["invoice_ids"], [invoice.id])
