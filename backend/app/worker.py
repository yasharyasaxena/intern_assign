import logging
import os
import signal
from threading import Event

from sqlalchemy import text

from app.db import get_engine
from app.inbound import tick as process_replies
from app.lifecycle import expire_promises
from app.outbound import tick as process_outbound


logger = logging.getLogger(__name__)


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
        if interval <= 0:
            raise ValueError("SCHEDULER_INTERVAL_SECONDS must be positive")
        logger.info("Worker ready")
        while not stop.is_set():
            for operation in (process_replies, expire_promises, process_outbound):
                if stop.is_set():
                    break
                try:
                    operation()
                except Exception:
                    logger.exception("Worker operation failed: %s", operation.__module__)
            stop.wait(interval)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
