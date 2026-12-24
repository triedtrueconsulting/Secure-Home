"""One login per camera, shared by the clip collector, settings and live view."""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .camera import CameraBusyError, TapoCamera
from .clips import Clip
from .settings import Caretaker

logger = logging.getLogger(__name__)

# How long a live view waits for a clip download to finish before giving up.
LIVE_WAIT_SECONDS = 5


class SharedCamera:
    """Stands in for TapoCamera and logs in only when something is needed."""

    def __init__(self, connect: Callable[[], TapoCamera], caretaker: Caretaker) -> None:
        self._connect = connect
        self._caretaker = caretaker
        self._camera: TapoCamera | None = None
        self._lock = threading.Lock()
        self.battery: int | None = None
        self._viewing = False
        self._viewed_at: float | None = None

    def fresh(self) -> "SharedCamera":
        """Start over with a new connection, as after an error."""
        with self._lock:
            self._forget()
        return self

    def viewed_within(self, seconds: float) -> bool:
        """Whether a live view is open, or was until this long ago."""
        return self._viewing or (
            self._viewed_at is not None and time.monotonic() - self._viewed_at < seconds
        )

    def _awake(self) -> TapoCamera:
        if self._camera is None:
            self._camera = self._connect()
        return self._camera

    def battery_percent(self) -> int | None:
        """Read the battery and, as this wakes the camera anyway, check on it."""
        with self._lock:
            camera = self._awake()
            self.battery = camera.battery_percent()
            try:
                self._caretaker.check(camera)
            # A failed settings check must not stop clips from being collected.
            except Exception as error:
                logger.warning(
                    "%s: could not check the settings: %s",
                    self._caretaker.camera_name,
                    error,
                )
            return self.battery

    def clips_since(self, cursor: int) -> list[Clip]:
        with self._lock:
            return self._awake().clips_since(cursor)

    def download(self, clip: Clip, folder: Path) -> Path:
        with self._lock:
            return self._awake().download(clip, folder)

    def live(self, write: Callable[[bytes], object], seconds: float) -> None:
        if not self._lock.acquire(timeout=LIVE_WAIT_SECONDS):
            raise CameraBusyError("The camera is in use, try again in a minute")
        self._viewing = True
        try:
            self._awake().live(write, seconds)
            self._sleep()
        except CameraBusyError:
            self._sleep()
            raise
        except Exception:
            self._forget()
            raise
        finally:
            self._viewed_at = time.monotonic()
            self._viewing = False
            self._lock.release()

    def close(self) -> None:
        """Let the camera sleep. The next use logs in again by itself."""
        with self._lock:
            self._sleep()

    def _sleep(self) -> None:
        if self._camera is not None:
            try:
                self._camera.close()
            except Exception as error:
                logger.debug("error while disconnecting: %s", error)

    def _forget(self) -> None:
        self._sleep()
        self._camera = None
