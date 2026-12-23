import logging
import math
import os
import signal
from datetime import UTC, datetime
from threading import Event, Thread

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db import get_engine
from app.inbound import tick as process_replies
from app.lifecycle import expire_promises
from app.operations import HEARTBEAT_SECONDS, record_worker_health
from app.outbound import tick as process_outbound

logger = logging.getLogger(__name__)


def _report(engine: Engine, **fields) -> None:
    try:
        record_worker_health(engine, datetime.now(UTC), **fields)
    except SQLAlchemyError:
        logger.exception("Worker could not update its health record")


def _keep_heartbeat(engine: Engine, stop: Event) -> None:
    while not stop.wait(HEARTBEAT_SECONDS):
        _report(engine)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    engine = get_engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        interval = float(os.getenv("SCHEDULER_INTERVAL_SECONDS", "5"))
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("SCHEDULER_INTERVAL_SECONDS must be positive")
        _report(engine)
        heartbeat = Thread(target=_keep_heartbeat, args=(engine, stop), daemon=True)
        heartbeat.start()
        logger.info("Worker ready")
        while not stop.is_set():
            _report(engine, last_cycle_started_at=datetime.now(UTC))
            failed = []
            for label, operation in (
                ("Reply processing", process_replies),
                ("Promise expiration", expire_promises),
                ("Email scheduling", process_outbound),
            ):
                if stop.is_set():
                    break
                try:
                    operation()
                except Exception:
                    failed.append(label)
                    logger.exception(
                        "Worker operation failed: %s", operation.__module__
                    )
            if failed:
                _report(
                    engine,
                    last_error=", ".join(failed) + " failed. See the worker logs.",
                )
            elif not stop.is_set():
                _report(engine, last_success_at=datetime.now(UTC), last_error=None)
            stop.wait(interval)
    finally:
        stop.set()
        engine.dispose()


if __name__ == "__main__":
    main()
