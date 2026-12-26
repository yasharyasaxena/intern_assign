"""Run inbound reply processing independently of reminder dispatch."""

import logging
import signal
from datetime import UTC, datetime
from threading import Event, Thread

from app.core.config import scheduler_interval
from app.core.database import get_engine
from app.email.inbound.processing import tick
from app.workers.heartbeat import _keep_heartbeat, _report


logger = logging.getLogger(__name__)
WORKER_ID = 2


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = Event()

    def request_stop(_signum, _frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    engine = get_engine()
    try:
        interval = scheduler_interval()
        _report(engine, worker_id=WORKER_ID)
        heartbeat = Thread(
            target=_keep_heartbeat, args=(engine, stop), kwargs={"worker_id": WORKER_ID}, daemon=True,
        )
        heartbeat.start()
        while not stop.is_set():
            _report(engine, worker_id=WORKER_ID, last_cycle_started_at=datetime.now(UTC))
            try:
                tick()
            except Exception:
                logger.exception("Reply worker cycle failed")
                _report(engine, worker_id=WORKER_ID, last_error="Reply worker cycle failed. See the worker logs.")
            else:
                _report(engine, worker_id=WORKER_ID, last_success_at=datetime.now(UTC), last_error=None)
            stop.wait(interval)
    finally:
        stop.set()
        engine.dispose()


if __name__ == "__main__":
    main()
