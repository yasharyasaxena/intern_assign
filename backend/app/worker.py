import logging
import signal
from threading import Event

from sqlalchemy import text

from app.db import get_engine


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
        logger.info("Worker ready in idle mode")
        stop.wait()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
