import logging
from datetime import UTC, datetime, timedelta
from threading import Event

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import WorkerHealth


logger = logging.getLogger(__name__)


HEARTBEAT_SECONDS = 10
HEARTBEAT_TIMEOUT = timedelta(seconds=45)
CYCLE_WARNING_AFTER = timedelta(minutes=3)


def record_worker_health(engine: Engine, now: datetime, *, worker_id: int = 1, **changes) -> None:
    fields = {"last_heartbeat_at": now, **changes}
    with Session(engine) as session, session.begin():
        session.execute(
            insert(WorkerHealth)
            .values(id=worker_id, **fields)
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


def _report(engine: Engine, **fields) -> None:
    try:
        record_worker_health(engine, datetime.now(UTC), **fields)
    except SQLAlchemyError:
        logger.exception("Worker could not update its health record")


def _keep_heartbeat(engine: Engine, stop: Event, worker_id: int = 1) -> None:
    while not stop.wait(HEARTBEAT_SECONDS):
        _report(engine, worker_id=worker_id)
