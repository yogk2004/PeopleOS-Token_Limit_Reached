"""`peopleos run channels`: Slack Socket Mode plus the outbox delivery loop for every channel."""

from __future__ import annotations

import signal
import threading

from peopleos.channels import dispatch
from peopleos.channels.slack import SlackAdapter
from peopleos.kernel.bootstrap import get_kernel
from peopleos.kernel.channels import load_adapters
from peopleos.kernel.channels.outbox import drain
from peopleos.kernel.db import DbContext
from peopleos.kernel.logging import configure_logging, get_logger

log = get_logger(__name__)


def main(poll_seconds: float = 2.0, once: bool = False, socket_mode: bool = True) -> None:
    kernel = get_kernel()
    configure_logging(kernel.settings.log_level)
    adapters = load_adapters(kernel.settings)
    active = [a for a in adapters.values() if a.configured and a.name != "web"]
    if not active:
        print(
            "No chat channel is configured. Put SLACK_BOT_TOKEN and SLACK_APP_TOKEN (Socket Mode) "
            "or TEAMS_APP_ID and TEAMS_APP_PASSWORD in .env; see docs/CHANNELS.md."
        )
        return
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_a: stop.set())
        except (ValueError, OSError):  # pragma: no cover
            pass
    slack = adapters.get("slack")
    if socket_mode and isinstance(slack, SlackAdapter) and slack.configured and slack.app_token:
        threading.Thread(
            target=slack.start_socket_mode,
            args=(lambda inbound: dispatch.handle(kernel, slack, inbound),),
            daemon=True,
            name="slack-socket-mode",
        ).start()
        print("slack: Socket Mode connecting (no public URL needed)")
    print(
        "channels: " + ", ".join(a.name for a in active) + f"; outbox sweep every {poll_seconds}s"
    )
    while not stop.is_set():
        for adapter in active:
            try:
                with kernel.db.tx(ctx=DbContext.system()) as conn:
                    res = drain(conn, adapter)
                if res["sent"] or res["failed"]:
                    log.info(
                        "outbox %s: sent %d failed %d", adapter.name, res["sent"], res["failed"]
                    )
            except Exception as exc:  # noqa: BLE001 - keep the loop alive through outages
                log.warning("outbox %s: %s", adapter.name, exc)
        if once:
            break
        stop.wait(poll_seconds)
