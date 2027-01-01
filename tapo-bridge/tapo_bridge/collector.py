"""Fetch new clips from one camera, waking it as rarely as possible."""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .camera import CameraBusyError, DownloadError, knock
from .clips import Clip, ClipStore
from .video import save
from .watcher import Watcher

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_FAILURE_WAIT_MINUTES = 60
# While watching works, still look for clips this often in case one was missed.
WATCHED_POLL_MINUTES = 60
# While these checks find nothing, watching misses nothing, and each one wakes the camera.
MAX_WATCHED_POLL_MINUTES = 240
# The camera refuses to hand over a clip in the first minute after it ends.
CLIP_SETTLE_SECONDS = 75
# Without a card there is nothing to fetch, only the settings to look after.
NO_CARD_POLL_MINUTES = 12 * 60
# Where the camera's Wi-Fi traffic can be heard, listening this often costs it nothing.
LISTEN_SECONDS = 1
# The newest clip can't be from further ahead than this.
CLOCK_JUMP_SECONDS = 3600
# A camera that has been silent for this long is tried in a way that wakes it, and then
# less and less often. One that answers in its sleep is never woken for this.
SILENT_SECONDS = 120
KNOCK_MINUTES = (0, 1, 5, 10, 20, 30)
OFFLINE_KNOCKS = 2
# After one that never answers in its sleep turned out to be there
KNOCK_AGAIN_MINUTES = 60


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
        last_viewed: Callable[[], float | None] = lambda: None,
        max_bytes: int | None = None,
        has_card: Callable[[], bool] = lambda: True,
        host: str | None = None,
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
        self._last_viewed = last_viewed
        self._has_card = has_card
        self._max_bytes = max_bytes
        self._last_check: float | None = None
        self._since = time.monotonic()
        self._heard_at: float | None = None
        self._knocks = 0
        self._knocked_at: float | None = None
        self._host = host

    def silent_seconds(self) -> float:
        """How long the camera has not been heard from in any way."""
        answered = self._watcher.last_answer() if self._watcher else None
        times = [at for at in (answered, self._heard_at) if at is not None]
        return time.monotonic() - max(times, default=self._since)

    @property
    def online(self) -> bool | None:
        """None while that isn't known yet."""
        if self._knocks >= OFFLINE_KNOCKS:
            return False
        answered = self._watcher.last_answer() if self._watcher else None
        return True if answered is not None or self._heard_at is not None else None

    def _check_online(self) -> None:
        if self._host is None:
            return
        now = time.monotonic()
        if self.silent_seconds() < SILENT_SECONDS:
            if self._knocks >= OFFLINE_KNOCKS:
                logger.info("%s: the camera is back", self.camera_name)
                self._last_check = None  # look after it now
            self._knocks = 0
            return
        if self._knocked_at is not None:
            minutes = KNOCK_MINUTES[min(self._knocks, len(KNOCK_MINUTES) - 1)]
            if self._heard_at is not None and not self._knocks:
                minutes = KNOCK_AGAIN_MINUTES
            if now - self._knocked_at < minutes * 60:
                return
        try:
            knock(self._host, tries=3)
        except OSError as error:
            self._knocks += 1
            if self._knocks == OFFLINE_KNOCKS:
                logger.warning("%s: the camera is offline: %s", self.camera_name, error)
        else:
            self._knocks = 0
            self._heard_at = time.monotonic()
        finally:
            self._knocked_at = time.monotonic()

    def run(self) -> None:
        # Start the cursor now, so clips recorded while the first
        # connection is failing are still collected later.
        try:
            self._store.cursor  # noqa: B018
        except OSError as error:
            logger.warning("%s: could not note the time: %s", self.camera_name, error)
        while not self._stopping.is_set():
            now = time.monotonic()
            # One that is offline gets looked after when it is back. Trying to sign in
            # until then would only take the time in which it may show up.
            offline = self._watcher is not None and self.online is False
            if now >= self.next_check(now) and not offline:
                self.poll()
                self._last_check = time.monotonic()
            elif self._watcher:
                self._look(self._watcher, now)
                self._check_online()
            now = time.monotonic()
            wait = max(self.next_check(now) - now, 0)
            if self._watcher:
                # One that is silent in its sleep only answers while it is awake,
                # which must not be missed.
                often = self._watcher.hears_traffic() or self._watcher.missed_answer()
                wait = min(wait, LISTEN_SECONDS if often else self._watch_seconds)
                if self.online is False:
                    wait = LISTEN_SECONDS
            self._stopping.wait(wait)

    def _look(self, watcher: Watcher, now: float) -> None:
        try:
            watcher.look(now, self._last_used())
        # Whatever goes wrong once, such as a full drive, must not end the watching.
        except Exception:
            logger.exception("%s: could not look for motion", self.camera_name)
        self.battery = watcher.battery or self.battery

    def _last_used(self) -> float:
        """When a check or live video last kept the camera awake."""
        return max(
            self._last_check,
            self._last_viewed() or self._last_check,
            self._knocked_at or self._last_check,
        )

    def next_check(self, now: float) -> float:
        if self._last_check is None:
            return now
        if not self.failures and not self._has_card():
            return self._last_check + NO_CARD_POLL_MINUTES * 60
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
            minutes = max(
                min(
                    WATCHED_POLL_MINUTES * 2**self._quiet_checks,
                    MAX_WATCHED_POLL_MINUTES,
                ),
                self._max_poll_minutes,
            )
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
            self._heard_at = time.monotonic()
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

        clips = camera.clips_since(self._cursor())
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
                self._fetch(camera, clip)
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

    def _cursor(self) -> int:
        """Where to go on, which has to make sense after the clock was corrected."""
        cursor, now = self._store.cursor, int(time.time())
        if cursor > now + CLOCK_JUMP_SECONDS:
            cursor = self._store.cursor = now
        return cursor

    def _fetch(self, camera: Camera, clip: Clip) -> None:
        """Copy a clip, or only what the recording from live video lacks of it."""
        pieces = self._store.missing(clip)
        if not pieces:
            return
        folder = self._store.incoming
        # Most often only the seconds before the live video started are missing. The
        # camera is asked for no more than up to the end of the last piece.
        wanted = Clip(clip.start, pieces[-1].end, clip.clock_error)
        path = camera.download(wanted, folder)
        if pieces == [wanted]:
            self._store.add(path, wanted)
            logger.info("%s: collected %s", self.camera_name, wanted.filename)
            return
        whole = path.rename(folder / "whole.mp4")
        for piece in pieces:
            target = folder / piece.filename
            skip = piece.start - clip.start
            if save(whole, target, skip, piece.end - piece.start):
                self._store.add(target, piece)
                logger.info("%s: filled in %s", self.camera_name, piece.filename)
        whole.unlink()

    def _disconnect(self) -> None:
        if self._camera is None:
            return
        try:
            self._camera.close()
        except Exception as error:
            logger.debug("%s: error while disconnecting: %s", self.camera_name, error)
        self._camera = None
