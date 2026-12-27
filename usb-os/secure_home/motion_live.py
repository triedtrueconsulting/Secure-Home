"""Says so at once when a camera notices movement in the alert hours, and shows it live.

The Tapo bridge records from the camera the moment it wakes up. This passes that on
to the screen and the phone. The screen shows the video that is being recorded
anyway, so watching it costs the camera's battery nothing.
"""

import json
import logging
import threading
import time
import urllib.request
from typing import Any

from . import files, live
from .incidents_store import place_of
from .incidents_store import settings as place_settings

try:
    # Added by the Bluetooth sensor: the silent switch and alerts to a phone
    from . import alerts, silent
except ImportError:
    alerts = silent = None

logger = logging.getLogger(__name__)

WAIT_SECONDS = 50
RETRY_SECONDS = 10
# How long the screen may still open a video that was offered
OFFER_SECONDS = 25
# An animal that stays around must not make the phone ring for hours. Movement within
# this time is still recorded, shown and listed on the phone, but without a sound.
QUIET_SECONDS = 600
# A number further ahead than this is from before the clock was set back.
AHEAD_MILLISECONDS = 60_000


class MotionLive:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._offer: dict[str, Any] | None = None
        self._told: dict[str, float] = {}
        self._newest = int(time.time() * 1000)

    def run(self) -> None:
        while True:
            try:
                for notice in self._ask_bridge():
                    self._newest = notice["id"]
                    self.noticed(notice, time.time())
            except OSError as error:
                # Normal while there are no cameras, or the bridge restarts.
                logger.debug("The Tapo bridge did not answer: %s", error)
                time.sleep(RETRY_SECONDS)
            # An answer that breaks off, for one, must not end the alerts.
            except Exception:
                logger.exception("Could not pass on movement")
                time.sleep(RETRY_SECONDS)

    def _ask_bridge(self) -> list[dict[str, Any]]:
        """New movement. The bridge answers when there is some, so this is quick."""
        now = int(time.time() * 1000)
        if self._newest > now + AHEAD_MILLISECONDS:
            self._newest = now
        address = f"{live.BRIDGE}/motion?after={self._newest}&wait={WAIT_SECONDS}"
        with urllib.request.urlopen(address, timeout=WAIT_SECONDS + 10) as answer:
            return json.load(answer)

    def noticed(self, notice: dict[str, Any], now: float) -> None:
        settings = files.load_settings()
        if not files.may_alert(settings, now) or (silent and silent.get()):
            return
        camera = notice["camera"]
        if settings["motion_live"] and notice["recording"]:
            with self._changed:
                self._offer = {"id": notice["id"], "camera": camera}
                self._changed.notify_all()
        quiet = 0 <= now - self._told.get(camera, 0) < QUIET_SECONDS
        if not quiet:
            self._told[camera] = now
            files.wake(now)
        if alerts:
            alerts.send(*message(notice, now), quiet=quiet, camera=camera)

    def offer(self) -> dict[str, Any] | None:
        """The camera to show now, or None."""
        offer = self._offer
        if offer and abs(time.time() - offer["id"] / 1000) < OFFER_SECONDS:
            return offer
        return None

    def next_offer(self, after: int, wait: float) -> dict[str, Any] | None:
        """Like offer, but waits for one that is newer than this."""

        def newer() -> dict[str, Any] | None:
            offer = self.offer()
            return offer if offer and offer["id"] > after else None

        with self._changed:
            return self._changed.wait_for(newer, min(wait, WAIT_SECONDS)) or None


def message(notice: dict[str, Any], now: float) -> tuple[str, str]:
    place = place_of(place_settings(), notice["camera"])
    clock = time.strftime("%H:%M", time.localtime(now))
    if notice["recording"]:
        where = files.computer()
        text = f"{clock}. Recording now. Watch it live in the app or on the {where}."
    else:
        text = f"{clock}. Not recorded: {notice['reason']}."
    return f"Movement at {place}", f"{text}\nCheck the cameras. Do not go out."
