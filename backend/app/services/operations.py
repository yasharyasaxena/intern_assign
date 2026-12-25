from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.email.inbound import processing
from app.email.outbound import jobs
from app.models import ActivityLog, InboundEvent, Invoice, InvoiceStatus, OutboundJob, WorkerHealth
from app.workers.heartbeat import _worker_status


FAILURES_PER_DIRECTION = 50


def _health_snapshot(session: Session, now: datetime) -> dict:
    def count(statement) -> int:
        return (
            session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        )

    unprocessed = select(InboundEvent.id).where(
        InboundEvent.provider.in_(processing.providers()),
        InboundEvent.processed_at.is_(None),
    )
    failed_inbound = unprocessed.where(InboundEvent.attempts >= processing.MAX_ATTEMPTS)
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
    )
    return {
        "worker": _worker_status(session.get(WorkerHealth, 1), now),
        "pendingReplies": count(
            unprocessed.where(InboundEvent.attempts < processing.MAX_ATTEMPTS)
        ),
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
            }
            for event in inbound_failures
        ],
    }


def retry_inbound(session: Session, event_id: int, now: datetime) -> None:
    event = session.scalar(
        select(InboundEvent).where(InboundEvent.id == event_id).with_for_update()
    )
    if not event or event.provider not in processing.providers():
        raise ValueError("Inbound event not found.")
    if event.processed_at is not None or event.attempts < processing.MAX_ATTEMPTS:
        raise ValueError(
            "Only inbound replies that exhausted their retries can be queued."
        )
    previous_error = event.last_error
    event.attempts = 0
    event.available_at = now
    event.last_error = None
    session.add(
        ActivityLog(
            event_type="REPLY_RETRY_REQUESTED",
            reason="A reviewer queued the failed reply for processing again.",
            details={"inbound_event_id": event.id, "previous_error": previous_error},
        )
    )
