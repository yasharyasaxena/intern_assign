import logging
import os
import signal
from datetime import UTC, datetime
from threading import Event, Thread

from sqlalchemy import text

from app.core.config import scheduler_interval
from app.core.database import get_engine
from app.email.inbound.processing import tick as process_replies
from app.email.outbound.jobs import tick as process_outbound
from app.services.promises import expire_promises
from app.workers.heartbeat import _keep_heartbeat, _report


logger = logging.getLogger(__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if os.getenv("INBOX_SIMULATION") == "1":
        from app.email.simulation import tick as dispatch_reminders
    else:
        dispatch_reminders = process_outbound
    stop = Event()

    def request_stop(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    engine = get_engine()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        interval = scheduler_interval()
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
                ("Email scheduling", dispatch_reminders),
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
