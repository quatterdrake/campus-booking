"""Worker process: `python -m app.worker`. Survives database restarts (logs and retries)."""
import logging
import os
import signal
import time

from sqlalchemy.exc import OperationalError

from app.services import jobs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("app.worker")

INTERVAL_SECONDS = float(os.getenv("WORKER_INTERVAL_SECONDS", "10"))
PURGE_EVERY_TICKS = 360  # ~1 hour at the default interval

_running = True


def _stop(signum, _frame):
    global _running
    _running = False
    log.info("signal %s received, finishing current tick", signum)


def tick(n: int) -> None:
    jobs.release_no_shows()
    jobs.dispatch_notifications()
    if n % PURGE_EVERY_TICKS == 0:
        removed = jobs.purge_idempotency_keys()
        if removed:
            log.info("purged %d expired idempotency keys", removed)


def main() -> None:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("worker started, interval=%ss", INTERVAL_SECONDS)
    n = 0
    while _running:
        try:
            tick(n)
        except OperationalError as exc:
            log.warning("database unavailable, will retry: %s", exc.orig)
        except Exception:
            log.exception("unexpected error in worker tick")
        n += 1
        time.sleep(INTERVAL_SECONDS)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
