"""The worker process: runs the engine loop until interrupted, plus the housekeeping that does
not belong to any one step: closing chat conversations that went quiet."""

from __future__ import annotations

import signal
import threading
from datetime import UTC, datetime

from peopleos.kernel.bootstrap import Kernel, build_kernel
from peopleos.kernel.db import DbContext
from peopleos.kernel.logging import configure_logging, get_logger
from peopleos.settings import get_settings

log = get_logger(__name__)

CONVERSATION_SWEEP_SECONDS = 60.0


def sweep_idle_conversations(kernel: Kernel) -> int:
    """Close every chat conversation quiet for longer than CHAT_IDLE_MINUTES; returns how many."""
    if "concierge" not in kernel.registry.packs:
        return 0
    convs = kernel.registry.load_module("concierge", "conversations.py")
    with kernel.db.tx(ctx=DbContext.system()) as conn:
        return int(
            convs.sweep_idle(
                conn, idle_minutes=convs.idle_minutes_of(kernel.settings), now=datetime.now(UTC)
            )
        )


def _conversation_sweeper(kernel: Kernel, stop: threading.Event) -> None:
    while not stop.wait(CONVERSATION_SWEEP_SECONDS):
        try:
            closed = sweep_idle_conversations(kernel)
            if closed:
                log.info("closed %d idle chat conversation(s)", closed)
        except Exception as exc:  # noqa: BLE001 - housekeeping never stops the worker
            log.warning("conversation sweep failed: %s", exc)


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
    threading.Thread(
        target=_conversation_sweeper, args=(kernel, stop), name="chat-sweeper", daemon=True
    ).start()
    kernel.engine.run_forever(stop=stop, poll_seconds=poll_seconds)


if __name__ == "__main__":  # pragma: no cover
    main()
