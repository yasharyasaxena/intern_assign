from datetime import datetime

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.email.inbound import processing
from app.email.outbound import jobs
from app.models import ActivityLog, InboundEvent, Invoice, InvoiceStatus, OutboundJob, WorkerHealth
from app.workers.heartbeat import _worker_status


FAILURES_PER_DIRECTION = 50
FAILED_REPLY = or_(
    InboundEvent.stage == "FAILED",
    and_(InboundEvent.stage == "RECEIVED", InboundEvent.attempts >= processing.MAX_ATTEMPTS),
)


def _health_snapshot(session: Session, now: datetime) -> dict:
    def count(statement) -> int:
        return (
            session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        )

    unprocessed = select(InboundEvent.id).where(
        InboundEvent.provider.in_(processing.providers()),
        InboundEvent.processed_at.is_(None),
    )
    failed_inbound = unprocessed.where(FAILED_REPLY)
    pending = unprocessed.where(~FAILED_REPLY)
    oldest = session.scalar(select(func.min(InboundEvent.received_at)).where(
        InboundEvent.id.in_(pending),
    ))
    failed_outbound = select(OutboundJob.id).where(OutboundJob.status == "FAILED")

    outbound_failures = session.execute(
        select(OutboundJob, Invoice)
        .join(Invoice, Invoice.id == OutboundJob.invoice_id)
        .where(OutboundJob.status == "FAILED")
        .order_by(OutboundJob.id.desc())
        .limit(FAILURES_PER_DIRECTION)
    )
    inbound_failures = session.scalars(
        select(InboundEvent)
        .where(InboundEvent.id.in_(failed_inbound))
        .order_by(InboundEvent.id.desc())
        .limit(FAILURES_PER_DIRECTION)
    ).all()
    affected_ids = {invoice_id for event in inbound_failures for invoice_id in _affected_ids(event)}
    invoice_numbers = dict(session.execute(
        select(Invoice.id, Invoice.invoice_no).where(Invoice.id.in_(affected_ids))
    ).all())
    return {
        "worker": _worker_status(session.get(WorkerHealth, 1), now),
        "replyWorker": _worker_status(session.get(WorkerHealth, 2), now),
        "pendingReplies": count(pending),
        "activeReplies": count(pending.where(InboundEvent.lease_expires_at > now)),
        "oldestPendingReplySeconds": max(0, int((now - oldest).total_seconds())) if oldest else None,
        "sentEmails": count(select(OutboundJob.id).where(OutboundJob.status == "SENT")),
        "failedInbound": count(failed_inbound),
        "failedOutbound": count(failed_outbound),
        "failedJobs": [
            {
                "id": str(job.id),
                "direction": "outbound",
                "invoiceNumber": invoice.invoice_no,
                "reason": job.last_error or "Email delivery failed.",
                "retryable": (
                    invoice.status == InvoiceStatus.CHASING
                    and invoice.chase_cycle == job.chase_cycle
                    and invoice.current_step + 1 == job.step
                    and job.created_at > now - jobs.RETRY_WINDOW
                ),
            }
            for job, invoice in outbound_failures
        ]
        + [
            {
                "id": str(event.id),
                "direction": "inbound",
                "invoiceNumber": None,
                "reason": event.last_error or "Reply processing failed.",
                "retryable": True,
                "affectedInvoices": sorted(invoice_numbers[i] for i in _affected_ids(event) if i in invoice_numbers),
                "dismissible": True,
            }
            for event in inbound_failures
        ],
    }


def _affected_ids(event: InboundEvent) -> list[int]:
    if event.verified_customer_id is None:
        return []
    return event.payload.get("_resolved_ids", event.payload.get("_verified_match", {}).get("ids", []))


def _failed_inbound_event(session: Session, event_id: int) -> InboundEvent:
    event = session.scalar(
        select(InboundEvent).where(InboundEvent.id == event_id).with_for_update()
    )
    if not event or event.provider not in processing.providers():
        raise ValueError("Inbound event not found.")
    failed = event.stage == "FAILED" or (
        event.stage == "RECEIVED" and event.attempts >= processing.MAX_ATTEMPTS
    )
    if event.processed_at is not None or not failed:
        raise ValueError("Only inbound replies that exhausted their retries can be changed.")
    return event


def retry_inbound(session: Session, event_id: int, now: datetime) -> None:
    event = _failed_inbound_event(session, event_id)
    previous_error = event.last_error
    event.attempts = 0
    event.stage = "RETRY"
    event.stage_attempts = 0
    event.claim_token = None
    event.lease_expires_at = None
    event.available_at = now
    event.last_error = None
    session.add(
        ActivityLog(
            event_type="REPLY_RETRY_REQUESTED",
            reason="A reviewer queued the failed reply for processing again.",
            details={"inbound_event_id": event.id, "previous_error": previous_error},
        )
    )


def dismiss_inbound(session: Session, event_id: int, now: datetime) -> None:
    event = _failed_inbound_event(session, event_id)
    event.stage = "DISMISSED"
    event.processed_at = now
    event.claim_token = None
    event.lease_expires_at = None
    session.add(ActivityLog(
        event_type="REPLY_FAILURE_DISMISSED",
        reason="A reviewer dismissed the failed reply and released its reminder hold.",
        details={"inbound_event_id": event.id, "invoice_ids": _affected_ids(event),
                 "previous_error": event.last_error},
    ))
