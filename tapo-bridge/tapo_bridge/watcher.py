"""Notice motion from the outside: a sleeping camera wakes up to record it."""

import logging
from collections.abc import Callable

from .discovery import Status

logger = logging.getLogger(__name__)

# Clips that turn up without the watcher having noticed any motion, before
# deciding that this camera model or network does not support watching.
MAX_MISSES = 3
ANSWER_VALID_SECONDS = 300


class Watcher:
    def __init__(
        self,
        name: str,
        ask: Callable[[], Status | None],
        on_motion: Callable[[], None],
    ) -> None:
        self.camera_name = name
        self._ask = ask
        self._on_motion = on_motion
        self._misses = 0
        self._last_answer: float | None = None
        self._seen_asleep = False
        self.in_motion = False
        self.noticed = False
        # When the camera went back to sleep after motion that is not collected yet
        self.motion_ended: float | None = None
        self.battery: int | None = None

    def works(self, now: float) -> bool:
        """Whether the camera can be relied on to show when it wakes up."""
        return (
            self._seen_asleep
            and self._misses < MAX_MISSES
            and self._last_answer is not None
            and now - self._last_answer < ANSWER_VALID_SECONDS
        )

    def look(self, now: float, woken_by_us: bool) -> None:
        status = self._ask()
        if status is None:
            return
        self._last_answer = now
        if status.battery is not None:
            self.battery = status.battery

        if status.sleeping:
            self._seen_asleep = True
            if self.in_motion:
                self.in_motion = False
                self.motion_ended = now
        elif self.works(now) and not woken_by_us and not self.in_motion:
            logger.info("%s: camera woke up", self.camera_name)
            self.in_motion = True
            self.noticed = True
            self._on_motion()

    def checked(self, started: float, found_clips: bool, settle: float) -> None:
        """Record the outcome of a real check that began at the given time."""
        if found_clips and self.works(started):
            if self.noticed:
                self._misses = 0
            else:
                self._misses += 1
                if self._misses == MAX_MISSES:
                    logger.warning(
                        "%s: wake-ups are being missed, going back to regular checks",
                        self.camera_name,
                    )
        if self.motion_ended is None or started - self.motion_ended >= settle:
            self.motion_ended = None
            self.noticed = self.in_motion
