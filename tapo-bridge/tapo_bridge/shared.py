"""One login per camera, shared by the clip collector, settings and live view."""

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .camera import CameraBusyError, TapoCamera
from .clips import Clip
from .settings import NO_CARD, Caretaker
from .transfers import Transfers

logger = logging.getLogger(__name__)

# How long a live view waits for a clip download to finish before giving up.
LIVE_WAIT_SECONDS = 5
# How long a sound waits for the camera to wake up, or for a download to finish.
SPEAK_WAIT_SECONDS = 20
CHECK_MINUTES = 60


class TimedLock:
    """A lock that knows since when it is held."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.since: float | None = None

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        taken = self._lock.acquire(blocking, timeout)
        if taken:
            self.since = time.monotonic()
        return taken

    def release(self) -> None:
        self.since = None
        self._lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


class SharedCamera:
    """Stands in for TapoCamera and logs in only when something is needed."""

    def __init__(self, connect: Callable[[], TapoCamera], caretaker: Caretaker) -> None:
        self._connect = connect
        self._caretaker = caretaker
        self._camera: TapoCamera | None = None
        self._lock = TimedLock()
        self.battery: int | None = None
        self.transfers = Transfers()
        self._viewing = False
        self._viewed_at: float | None = None
        # The camera, from its first live picture on until live video ends
        self._streaming: TapoCamera | None = None
        self._speaking = False
        self._spoke_at: float | None = None

    def fresh(self) -> "SharedCamera":
        """Start over with a new connection, as after an error."""
        with self._lock:
            self._forget()
        return self

    def last_viewed(self) -> float | None:
        """When live video or a sound last ended. If one is still on, that is now."""
        if self._viewing or self._speaking:
            return time.monotonic()
        times = [at for at in (self._viewed_at, self._spoke_at) if at is not None]
        return max(times, default=None)

    def stuck_seconds(self) -> float:
        """How long one and the same use of the camera has been going on."""
        since = self._lock.since
        return 0 if since is None else time.monotonic() - since

    def has_card(self) -> bool:
        """Whether to look for clips. Until the camera has said no, assume so."""
        return self._caretaker.state.get("sd_card") not in NO_CARD

    def check_after_recording(self) -> None:
        """Look at the settings, and for a card, if that was not done lately."""
        minutes = self._caretaker.minutes_since_check()
        if minutes is None or minutes >= CHECK_MINUTES:
            try:
                self.battery_percent()
            finally:
                self.close()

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
            if not self.has_card():
                return []
            return self._awake().clips_since(cursor)

    def download(self, clip: Clip, folder: Path) -> Path:
        with self._lock:
            camera = self._awake()
            with self.transfers.measure("clip") as transfer:
                path = camera.download(clip, folder)
                transfer.add(path.stat().st_size)
            return path

    def live(
        self, write: Callable[[bytes], object], seconds: float, small: bool = False
    ) -> None:
        if not self._lock.acquire(timeout=LIVE_WAIT_SECONDS):
            raise CameraBusyError("The camera is in use, try again in a minute")
        self._viewing = True

        try:
            with self.transfers.measure("live") as transfer:

                def pass_on(chunk: bytes) -> None:
                    self._streaming = self._camera
                    transfer.add(len(chunk))
                    write(chunk)

                self._awake().live(pass_on, seconds, small)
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
            self._streaming = None
            self._lock.release()

    def speak(self, sound: Path, stop: threading.Event) -> None:
        """Play a sound on the camera's speaker, also while it sends live video.

        The login is only held until the speaker has its own connection, so that a
        long sound never keeps the camera from recording.
        """
        camera, holding = self._for_speaking(stop)
        if camera is None:
            return
        opened = False

        def let_go() -> None:
            nonlocal holding, opened
            opened = True
            if holding:
                holding = False
                self._lock.release()

        self._speaking = True
        try:
            if holding:
                camera.wake()
            camera.speak(sound, stop, let_go)
        except Exception:
            if holding:  # the login may be what failed
                self._forget()
            raise
        finally:
            self._spoke_at = time.monotonic()
            self._speaking = False
            if holding:
                self._lock.release()
            if opened and self._lock.acquire(blocking=False):
                self._sleep()
                self._lock.release()

    def _for_speaking(self, stop: threading.Event) -> tuple[TapoCamera | None, bool]:
        """The camera to play on, and whether its lock is now held for that."""
        until = time.monotonic() + SPEAK_WAIT_SECONDS
        while time.monotonic() < until:
            if stop.is_set():
                return None, False
            if camera := self._streaming:
                return camera, False
            if self._lock.acquire(timeout=0.1):
                try:
                    return self._awake(), True
                except BaseException:
                    self._lock.release()
                    raise
        raise CameraBusyError("The camera is in use, try again in a minute")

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
