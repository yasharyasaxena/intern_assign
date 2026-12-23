"""Report worker health and enable deliberate retries of failed jobs."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app import inbound, outbound
from app.db import get_engine
from app.models import (
    ActivityLog,
    InboundEvent,
    Invoice,
    InvoiceStatus,
    OutboundJob,
    WorkerHealth,
)
from app.workspace import check_operator_origin

router = APIRouter(
    prefix="/api/v1/automation", dependencies=[Depends(check_operator_origin)]
)

HEARTBEAT_SECONDS = 10
HEARTBEAT_TIMEOUT = timedelta(seconds=45)
CYCLE_WARNING_AFTER = timedelta(minutes=3)
FAILURES_PER_DIRECTION = 50


def record_worker_health(engine: Engine, now: datetime, **changes) -> None:
    fields = {"last_heartbeat_at": now, **changes}
    with Session(engine) as session, session.begin():
        session.execute(
            insert(WorkerHealth)
            .values(id=1, **fields)
            .on_conflict_do_update(
                index_elements=[WorkerHealth.id],
                set_={
                    **changes,
                    "last_heartbeat_at": func.greatest(
                        WorkerHealth.last_heartbeat_at, now
                    ),
                },
            )
        )


def _worker_status(health: WorkerHealth | None, now: datetime) -> dict:
    if not health:
        return {
            "lastHeartbeat": None,
            "lastSuccess": None,
            "state": "offline",
            "lastError": None,
        }
    state = "online"
    if now - health.last_heartbeat_at > HEARTBEAT_TIMEOUT:
        state = "offline"
    elif health.last_error or (
        health.last_cycle_started_at
        and (
            not health.last_success_at
            or health.last_success_at < health.last_cycle_started_at
        )
        and now - health.last_cycle_started_at > CYCLE_WARNING_AFTER
    ):
        state = "degraded"
    return {
        "lastHeartbeat": health.last_heartbeat_at.astimezone(UTC).isoformat(),
        "lastSuccess": health.last_success_at.astimezone(UTC).isoformat()
        if health.last_success_at
        else None,
        "state": state,
        "lastError": health.last_error,
    }


def _health_snapshot(session: Session, now: datetime) -> dict:
    def count(statement) -> int:
        return (
            session.scalar(select(func.count()).select_from(statement.subquery())) or 0
        )

    unprocessed = select(InboundEvent.id).where(
        InboundEvent.provider == "resend",
        InboundEvent.processed_at.is_(None),
    )
    failed_inbound = unprocessed.where(InboundEvent.attempts >= inbound.MAX_ATTEMPTS)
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
            unprocessed.where(InboundEvent.attempts < inbound.MAX_ATTEMPTS)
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
                    and job.created_at > now - outbound.RETRY_WINDOW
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
    if not event or event.provider != "resend":
        raise ValueError("Inbound event not found.")
    if event.processed_at is not None or event.attempts < inbound.MAX_ATTEMPTS:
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


@router.get("/health")
def automation_health():
    with Session(get_engine()) as session:
        return _health_snapshot(session, datetime.now(UTC))


@router.post("/jobs/{direction}/{job_id}/retry")
def retry_failed_job(direction: Literal["inbound", "outbound"], job_id: int):
    if not 1 <= job_id <= 2_147_483_647:
        raise HTTPException(status_code=404, detail="Job not found.")
    operation = retry_inbound if direction == "inbound" else outbound.retry_job
    try:
        with Session(get_engine()) as session, session.begin():
            operation(session, job_id, datetime.now(UTC))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"queued": True}
