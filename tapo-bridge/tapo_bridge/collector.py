"""Fetch new clips from one camera, waking it as rarely as possible."""

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from .camera import CameraBusyError, DownloadError
from .clips import Clip, ClipStore

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
MAX_FAILURE_WAIT_MINUTES = 60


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
        self._attempts: dict[Clip, int] = {}
        self.battery: int | None = None

    def run(self) -> None:
        # Start the cursor now, so clips recorded while the first
        # connection is failing are still collected later.
        self._store.cursor  # noqa: B018
        while not self._stopping.is_set():
            self.poll()
            self._stopping.wait(self.wait_minutes() * 60)

    def wait_minutes(self) -> int:
        """Wait longer when it is quiet, to save battery, and after failures.

        Repeated bad logins lock the camera.
        """
        if self.failures:
            longest = max(MAX_FAILURE_WAIT_MINUTES, self._max_poll_minutes)
            return min(self._poll_minutes * 2**self.failures, longest)
        return min(self._poll_minutes * 2**self._quiet_checks, self._max_poll_minutes)

    def poll(self) -> None:
        try:
            self._store.delete_older_than(self._retain_days)
            if self._camera is None:
                self._camera = self._connect()
            self._collect(self._camera)
            self.failures = 0
        # pytapo raises plain Exception for most camera errors
        except Exception as error:
            self.failures = min(self.failures + 1, 10)
            logger.warning(
                "%s: could not collect clips, next try in %s minutes: %s",
                self.camera_name,
                self.wait_minutes(),
                error,
            )
            self._disconnect()

    def _collect(self, camera: Camera) -> None:
        self.battery = camera.battery_percent()
        if self.battery is not None and self.battery < self._min_battery:
            logger.warning(
                "%s: battery at %s%%, leaving clips on the camera",
                self.camera_name,
                self.battery,
            )
            self._quiet_checks = min(self._quiet_checks + 1, 10)
            return

        clips = camera.clips_since(self._store.cursor)
        self._quiet_checks = 0 if clips else min(self._quiet_checks + 1, 10)
        for clip in clips:
            if self._stopping.is_set():
                return
            try:
                self._store.add(camera.download(clip, self._store.incoming), clip)
                logger.info("%s: collected %s", self.camera_name, clip.filename)
            except CameraBusyError as error:
                logger.info("%s: %s, will try again", self.camera_name, error)
                return
            except DownloadError as error:
                self._attempts[clip] = self._attempts.get(clip, 0) + 1
                if self._attempts[clip] < MAX_ATTEMPTS:
                    logger.warning(
                        "%s: %s for %s, will try again",
                        self.camera_name,
                        error,
                        clip.filename,
                    )
                    return
                logger.error(
                    "%s: gave up on %s, it is still on the camera's card",
                    self.camera_name,
                    clip.filename,
                )
            self._attempts.pop(clip, None)
            self._store.cursor = clip.start

    def _disconnect(self) -> None:
        if self._camera is None:
            return
        try:
            self._camera.close()
        except Exception as error:
            logger.debug("%s: error while disconnecting: %s", self.camera_name, error)
        self._camera = None
