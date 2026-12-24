"""Fetch new clips from one camera, waking it as rarely as possible."""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .camera import CameraBusyError, DownloadError
from .clips import Clip, ClipStore
from .watcher import Watcher

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_FAILURE_WAIT_MINUTES = 60
# While watching works, still look for clips this often in case one was missed.
WATCHED_POLL_MINUTES = 60
# The camera refuses to hand over a clip in the first minute after it ends.
CLIP_SETTLE_SECONDS = 75
# The camera can stay awake this long after a check.
FALL_ASLEEP_SECONDS = 20


class Camera(Protocol):
    def battery_percent(self) -> int | None: ...
    def clips_since(self, cursor: int) -> list[Clip]: ...
    def download(self, clip: Clip, folder: Path) -> Path: ...
    def close(self) -> None: ...


class Collector(threading.Thread):
    def __init__(
        self,
        name: str,
        connect: Callable[[], Camera],
        store: ClipStore,
        poll_minutes: int,
        max_poll_minutes: int,
        min_battery: int,
        retain_days: int,
        stopping: threading.Event,
        watcher: Watcher | None = None,
        watch_seconds: int = 0,
        viewed_within: Callable[[float], bool] = lambda seconds: False,
        max_bytes: int | None = None,
    ) -> None:
        super().__init__(name=f"collect-{name}", daemon=True)
        self.camera_name = name
        self._connect = connect
        self._camera: Camera | None = None
        self._store = store
        self._poll_minutes = poll_minutes
        self._max_poll_minutes = max_poll_minutes
        self._quiet_checks = 0
        self._min_battery = min_battery
        self._retain_days = retain_days
        self._stopping = stopping
        self.failures = 0
        # By the camera's own start time, which stays the same between checks
        self._attempts: dict[int, int] = {}
        self.battery: int | None = None
        self._unfinished = False
        self._watcher = watcher
        self._watch_seconds = watch_seconds
        self._viewed_within = viewed_within
        self._max_bytes = max_bytes
        self._last_check: float | None = None

    def run(self) -> None:
        # Start the cursor now, so clips recorded while the first
        # connection is failing are still collected later.
        self._store.cursor  # noqa: B018
        while not self._stopping.is_set():
            now = time.monotonic()
            if now >= self.next_check(now):
                self.poll()
                self._last_check = time.monotonic()
            elif self._watcher:
                self._watcher.look(now, woken_by_us=self._woken_by_us(now))
                self.battery = self._watcher.battery or self.battery
            now = time.monotonic()
            wait = max(self.next_check(now) - now, 0)
            if self._watcher:
                wait = min(wait, self._watch_seconds)
            self._stopping.wait(wait)

    def _woken_by_us(self, now: float) -> bool:
        """Whether a check or a live view, not motion, explains an awake camera."""
        return now - self._last_check < FALL_ASLEEP_SECONDS or self._viewed_within(
            FALL_ASLEEP_SECONDS
        )

    def next_check(self, now: float) -> float:
        if self._last_check is None:
            return now
        minutes = self.wait_minutes()
        watcher = self._watcher
        if (
            watcher is None
            or self.failures
            or self._unfinished
            or not watcher.works(now)
        ):
            return self._last_check + minutes * 60
        if watcher.motion_ended is not None:
            return max(
                watcher.motion_ended + CLIP_SETTLE_SECONDS,
                self._last_check + self._poll_minutes * 60,
            )
        if not watcher.in_motion:
            minutes = max(WATCHED_POLL_MINUTES, self._max_poll_minutes)
        return self._last_check + minutes * 60

    def wait_minutes(self) -> int:
        """Wait longer when it is quiet, to save battery, and after failures.

        Repeated bad logins lock the camera.
        """
        if self.failures:
            longest = max(MAX_FAILURE_WAIT_MINUTES, self._max_poll_minutes)
            return min(self._poll_minutes * 2**self.failures, longest)
        return min(self._poll_minutes * 2**self._quiet_checks, self._max_poll_minutes)

    def poll(self) -> None:
        started = time.monotonic()
        try:
            self._store.delete_older_than(self._retain_days)
            if self._camera is None:
                self._camera = self._connect()
            found_clips = self._collect(self._camera)
            self.failures = 0
            if self._watcher:
                self._watcher.checked(started, found_clips, CLIP_SETTLE_SECONDS)
            # An open connection keeps the camera awake. It logs in again next time.
            self._camera.close()
        # pytapo raises plain Exception for most camera errors
        except Exception as error:
            self.failures = min(self.failures + 1, 10)
            logger.warning(
                "%s: could not collect clips, next try in %s minutes: %s",
                self.camera_name,
                self.wait_minutes(),
                error,
            )
            if self._watcher and self._watcher.works(started):
                logger.warning(
                    "%s: the camera answers in its sleep but could not be reached. "
                    "See 'answers but won't wake up' in the README",
                    self.camera_name,
                )
            self._disconnect()

    def _collect(self, camera: Camera) -> bool:
        """Copy new clips and return whether there were any."""
        self.battery = camera.battery_percent()
        if self.battery is not None and self.battery < self._min_battery:
            logger.warning(
                "%s: battery at %s%%, leaving clips on the camera",
                self.camera_name,
                self.battery,
            )
            self._quiet_checks = min(self._quiet_checks + 1, 10)
            return False

        clips = camera.clips_since(self._store.cursor)
        self._quiet_checks = 0 if clips else min(self._quiet_checks + 1, 10)
        self._unfinished = bool(clips)
        for clip in clips:
            camera_start = clip.start - (clip.clock_error or 0)
            if self._stopping.is_set():
                break
            if self._max_bytes and not self._store.make_room(self._max_bytes):
                logger.warning(
                    "%s: too many clips are waiting for Frigate, leaving new ones "
                    "on the camera. Check that Frigate is running",
                    self.camera_name,
                )
                break
            try:
                self._store.add(camera.download(clip, self._store.incoming), clip)
                logger.info("%s: collected %s", self.camera_name, clip.filename)
            except CameraBusyError as error:
                logger.info("%s: %s, will try again", self.camera_name, error)
                break
            except DownloadError as error:
                self._attempts[camera_start] = self._attempts.get(camera_start, 0) + 1
                if self._attempts[camera_start] < MAX_ATTEMPTS:
                    logger.warning(
                        "%s: %s for %s, will try again",
                        self.camera_name,
                        error,
                        clip.filename,
                    )
                    break
                logger.error(
                    "%s: gave up on %s, it is still on the camera's card",
                    self.camera_name,
                    clip.filename,
                )
            self._attempts.pop(camera_start, None)
            self._store.cursor = clip.start
        else:
            self._unfinished = False
        return bool(clips)

    def _disconnect(self) -> None:
        if self._camera is None:
            return
        try:
            self._camera.close()
        except Exception as error:
            logger.debug("%s: error while disconnecting: %s", self.camera_name, error)
        self._camera = None
