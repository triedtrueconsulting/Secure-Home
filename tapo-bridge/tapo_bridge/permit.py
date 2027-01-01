"""Whether this computer may use the cameras now.

A camera takes one connection. When a second computer stands by to take over, only one
of the two may ever connect. This computer then needs a permit, which runs out within
seconds unless it is renewed. See usb-os/secure_home/standby.py, which looks after it.
"""

import json
import logging
import os
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# Only there when a second computer stands by
NEEDED = Path("/etc/secure-home/standby.json")
PERMIT = Path("/run/secure-home/camera-permit.json")
BOOT = Path("/proc/sys/kernel/random/boot_id")
LOOK_SECONDS = 0.25
# The clock that the permit goes by stands still while a PC sleeps. The time of day is
# corrected right after, and then no longer fits.
CLOCK_JUMP_SECONDS = 5
OTHER = "The other computer runs the cameras now"


def ahead() -> float:
    return time.time() - time.monotonic()


def is_needed() -> bool:
    return NEEDED.exists()


def is_given() -> bool:
    if not is_needed():
        return True
    try:
        told = json.loads(PERMIT.read_text())
        return (
            told["boot"] == BOOT.read_text().strip()
            and time.monotonic() < told["until"]
            and abs(ahead() - told["ahead"]) < CLOCK_JUMP_SECONDS
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def check() -> None:
    """Call right before connecting to a camera."""
    from .camera import CameraBusyError  # needs more than who only asks has

    if not is_given():
        raise CameraBusyError(OTHER)


def end_when_changed(given: bool) -> None:
    """End this program at once when that changes, and with it every connection.

    Whatever looks after it starts it again, and it then does what fits.
    """

    def watch() -> None:
        while is_given() == given:
            time.sleep(LOOK_SECONDS)
        # Not a tidy end, which could take longer than the other computer waits.
        logger.info("This computer %s", "must stop now" if given else "takes over")
        os._exit(0)

    threading.Thread(target=watch, name="permit", daemon=True).start()
