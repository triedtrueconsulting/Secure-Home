"""Live view on demand, with limits so that it cannot drain the battery."""

import threading
import time
from collections import deque
from collections.abc import Callable

from .shared import SharedCamera

MAX_SECONDS = 120
HOURLY_SECONDS = 600


class LiveRefusedError(Exception):
    """Opening the live view now would cost too much battery."""


class LiveView:
    def __init__(self, camera: SharedCamera, min_battery: int) -> None:
        self._camera = camera
        self._min_battery = min_battery
        self._sessions: deque[tuple[float, float]] = deque()
        self._lock = threading.Lock()

    def seconds_left(self) -> float:
        """How long a view may last now, given the past hour's use."""
        now = time.monotonic()
        with self._lock:
            while self._sessions and self._sessions[0][0] < now - 3600:
                self._sessions.popleft()
            used = sum(seconds for _, seconds in self._sessions)
        return min(MAX_SECONDS, HOURLY_SECONDS - used)

    def watch(self, write: Callable[[bytes], object]) -> None:
        """Send live video to write until the time is up or write fails."""
        battery = self._camera.battery
        if battery is not None and battery < self._min_battery:
            raise LiveRefusedError(f"The battery is at {battery}%, live view is off")
        seconds = self.seconds_left()
        if seconds < 1:
            raise LiveRefusedError(
                f"Live view was used for {HOURLY_SECONDS // 60} minutes in the past "
                "hour. Try again later, to save the battery"
            )
        started = time.monotonic()
        try:
            self._camera.live(write, seconds)
        finally:
            ended = time.monotonic()
            with self._lock:
                self._sessions.append((ended, ended - started))
