"""Worker process: `python -m bihive.worker`. Locally the web process runs the same loop in threads."""

import logging
import signal
import threading
import time

from . import jobs
from .config import get_settings
from .context import configure_logging

log = logging.getLogger("bihive.worker")


def _timetable(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            jobs.tick()
        except Exception:
            log.exception("The timetable failed")
        stop.wait(60)


def _poll(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            found = jobs.due_jobs()
            for job_id in found:
                if stop.is_set():
                    return
                jobs.run_job(job_id)
        except Exception:
            log.exception("The job loop failed")
            found = []
        if not found:
            stop.wait(0.5)


def _listen(stop: threading.Event) -> None:
    from .bus import receive

    while not stop.is_set():
        try:
            receive(jobs.run_job, stop)
        except Exception:
            log.exception("Service Bus connection lost")
            stop.wait(5)


def start(stop: threading.Event, count: int = 2) -> list[threading.Thread]:
    loop = _listen if get_settings().service_bus_namespace else _poll
    targets = [_timetable, *([loop] * count)]
    if loop is _listen:
        targets.append(_poll_slowly)
    threads = [threading.Thread(target=t, args=(stop,), daemon=True, name=f"worker-{i}") for i, t in enumerate(targets)]
    for thread in threads:
        thread.start()
    return threads


def _poll_slowly(stop: threading.Event) -> None:
    """Safety net: picks up jobs whose message was lost."""
    while not stop.wait(120):
        for job_id in jobs.due_jobs():
            jobs.run_job(job_id)


def main() -> None:
    configure_logging()
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    threads = start(stop)
    log.info("Worker started")
    while not stop.is_set():
        time.sleep(1)
    for thread in threads:
        thread.join(timeout=25)


if __name__ == "__main__":
    main()
