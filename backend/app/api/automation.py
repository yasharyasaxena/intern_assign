from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.classifier import classifier_identity
from app.api.dependencies import check_operator_origin
from app.core.database import get_engine
from app.email.outbound import campaign, jobs
from app.models import AutomationSettings, Invoice, InvoiceStatus
from app.services.operations import _health_snapshot, dismiss_inbound, retry_inbound


router = APIRouter(prefix="/api/v1", dependencies=[Depends(check_operator_origin)])


@router.get("/automation/status")
def automation_status():
    with Session(get_engine()) as session:
        settings = session.get(AutomationSettings, 1)
        counts = dict(session.execute(select(
            Invoice.status, func.count(Invoice.id),
        ).group_by(Invoice.status)).all())
        error = None
        config = {}
        classifier = None
        try:
            config = campaign.validate_configuration(session)
            classifier = classifier_identity()
        except (ValueError, RuntimeError, OSError) as exception:
            error = str(exception)
        return {
            "paused": settings.paused if settings else False,
            "ready": counts.get(InvoiceStatus.READY, 0),
            "chasing": counts.get(InvoiceStatus.CHASING, 0),
            "configured": error is None, "configurationError": error,
            "capacityWarning": config.get("capacity_warning"),
            "recipientSource": config.get("recipient_source"),
            "classifier": classifier,
        }


@router.post("/automation/start")
def start():
    try:
        with Session(get_engine()) as session, session.begin():
            count = campaign.start_campaign(session, datetime.now(UTC))
            classifier_identity()
    except (ValueError, RuntimeError, OSError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"started": count}


@router.post("/automation/pause")
def pause():
    with Session(get_engine()) as session, session.begin():
        campaign.set_paused(session, True)
    return {"paused": True}


@router.post("/automation/resume")
def resume():
    with Session(get_engine()) as session, session.begin():
        campaign.set_paused(session, False)
    return {"paused": False}


@router.get("/automation/health")
def automation_health():
    with Session(get_engine()) as session:
        return _health_snapshot(session, datetime.now(UTC))


@router.post("/automation/jobs/{direction}/{job_id}/retry")
def retry_failed_job(direction: Literal["inbound", "outbound"], job_id: int):
    if not 1 <= job_id <= 2_147_483_647:
        raise HTTPException(status_code=404, detail="Job not found.")
    operation = retry_inbound if direction == "inbound" else jobs.retry_job
    try:
        with Session(get_engine()) as session, session.begin():
            operation(session, job_id, datetime.now(UTC))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"queued": True}


@router.post("/automation/jobs/inbound/{job_id}/dismiss")
def dismiss_failed_reply(job_id: int):
    if not 1 <= job_id <= 2_147_483_647:
        raise HTTPException(status_code=404, detail="Job not found.")
    try:
        with Session(get_engine()) as session, session.begin():
            dismiss_inbound(session, job_id, datetime.now(UTC))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return {"dismissed": True}
