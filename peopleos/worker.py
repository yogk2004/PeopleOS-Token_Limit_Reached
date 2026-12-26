"""The worker process: runs the engine loop until interrupted."""

from __future__ import annotations

import signal
import threading

from peopleos.kernel.bootstrap import build_kernel
from peopleos.kernel.logging import configure_logging, get_logger
from peopleos.settings import get_settings

log = get_logger(__name__)


def main(worker_id: str = "worker-1", poll_seconds: float = 0.5) -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    kernel = build_kernel(worker_id=worker_id)
    stop = threading.Event()

    def _stop(*_a: object) -> None:
        log.info("worker stopping")
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):  # pragma: no cover - not main thread / platform
            pass
    kernel.engine.run_forever(stop=stop, poll_seconds=poll_seconds)


if __name__ == "__main__":  # pragma: no cover
    main()
