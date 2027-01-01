"""Notice motion from the outside: a sleeping camera wakes up to record it."""

import logging
from collections.abc import Callable

from .discovery import Status

logger = logging.getLogger(__name__)

# Clips that turn up without the watcher having noticed any motion, before
# deciding that this camera model or network does not support watching.
MAX_MISSES = 3
ANSWER_VALID_SECONDS = 300
# The camera can stay awake this long after we used it.
FALL_ASLEEP_SECONDS = 20
# Where the camera's traffic can be heard, a quiet camera is asked only this often.
QUIET_ASK_SECONDS = 30
# For a camera that cannot be asked: this many packets between two looks, after
# this long without, count as waking up. Both are guesses until tried on a camera.
BURST_PACKETS = 15
BURST_QUIET_SECONDS = 60
# Some cameras may not answer in their sleep. After this many questions without an
# answer, one that says it is awake has just woken up, or came back.
SILENT_ASKS = 3
# Such a camera may still see something after its first recording. A camera that is
# always awake looks the same after it was cut off, and must not record for ever.
SILENT_MOTION_SECONDS = 600


class Watcher:
    def __init__(
        self,
        name: str,
        ask: Callable[[], Status | None],
        on_motion: Callable[[], None],
        packets: Callable[[], int | None] = lambda: None,
        on_battery: Callable[[int], None] = lambda level: None,
    ) -> None:
        self.camera_name = name
        self._ask = ask
        self._on_motion = on_motion
        self._count_packets = packets
        self._on_battery = on_battery
        self._misses = 0
        self._last_answer: float | None = None
        self._seen_asleep = False
        self._asleep_at: float | None = None
        self._told_at: float | None = None
        self.in_motion = False
        self.noticed = False
        # When the camera went back to sleep after motion that is not collected yet
        self.motion_ended: float | None = None
        self.battery: int | None = None

        self._packets: int | None = None
        self._asked_at: float | None = None
        self._sleeping = False
        self._burst_at: float | None = None
        self._silent_asks = 0
        self._last_alarm: int | None = None
        self._spoke_up_at: float | None = None

    def last_answer(self) -> float | None:
        return self._last_answer

    def missed_answer(self) -> bool:
        return self._silent_asks > 0

    def is_silent(self) -> bool:
        return self._silent_asks >= SILENT_ASKS

    def works(self, now: float) -> bool:
        """Whether the camera can be relied on to show when it wakes up."""
        return (
            self._seen_asleep
            and self._misses < MAX_MISSES
            and self._last_answer is not None
            and now - self._last_answer < ANSWER_VALID_SECONDS
        )

    def hears_traffic(self) -> bool:
        return self._packets is not None

    def look(self, now: float, last_used: float | None = None) -> None:
        """See whether the camera woke up. last_used is when we last kept it awake."""
        new_packets = self._new_packets()
        if (
            new_packets == 0
            and self._sleeping
            and now - self._asked_at < QUIET_ASK_SECONDS
        ):
            return
        status = self._ask()
        self._asked_at = now
        # Our question and its answer are traffic too.
        self._new_packets()
        if status is None:
            self._silent_asks += 1
            if self.is_silent():
                self._asleep_at = now  # as far as anyone can tell
                if self.in_motion:
                    self.in_motion = False
                    self.motion_ended = now
            self._look_at_traffic(now, last_used, new_packets)
            return
        self._last_answer = now
        was_silent = self.is_silent()
        self._silent_asks = 0
        if was_silent:
            self._spoke_up_at = now
        alarm_before, self._last_alarm = self._last_alarm, status.last_alarm
        self._sleeping = status.sleeping
        if status.battery is not None:
            self.battery = status.battery
            self._on_battery(status.battery)

        if status.sleeping:
            self._seen_asleep = True
            slept_before, self._asleep_at = self._asleep_at, now
            if self.in_motion:
                self.in_motion = False
                self.motion_ended = now
            elif (
                None not in (alarm_before, status.last_alarm, slept_before)
                and status.last_alarm > alarm_before
                and (last_used is None or last_used < slept_before)
            ):
                logger.info("%s: camera woke up and slept again", self.camera_name)
                self._tell(now)
        elif (self.works(now) or self._just_spoke_up(now)) and not self._awake_for_us(
            now, last_used
        ):
            if not self.in_motion:
                logger.info("%s: camera woke up", self.camera_name)
            elif last_used is None or last_used <= self._told_at:
                return  # still the same motion, already dealt with
            self._tell(now)

    def _just_spoke_up(self, now: float) -> bool:
        at = self._spoke_up_at
        return at is not None and now - at < SILENT_MOTION_SECONDS

    def _tell(self, now: float) -> None:
        self._told_at = now
        self.in_motion = self.noticed = True
        self._on_motion()

    def _awake_for_us(self, now: float, last_used: float | None) -> bool:
        if last_used is None or now - last_used >= FALL_ASLEEP_SECONDS:
            return False
        # If it slept since then, something else woke it.
        return self._asleep_at is None or self._asleep_at <= last_used

    def _new_packets(self) -> int | None:
        before, self._packets = self._packets, self._count_packets()
        if before is None or self._packets is None:
            return None
        # The count starts over when the camera joins the network again.
        return self._packets - before if self._packets >= before else self._packets

    def _look_at_traffic(
        self, now: float, last_used: float | None, new_packets: int | None
    ) -> None:
        """Fall back on traffic alone, for a camera that never says if it sleeps."""
        if self._last_answer is not None or (new_packets or 0) < BURST_PACKETS:
            return
        quiet = self._burst_at is None or now - self._burst_at > BURST_QUIET_SECONDS
        self._burst_at = now
        if quiet and not self._awake_for_us(now, last_used):
            logger.info("%s: camera started sending", self.camera_name)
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
