"""Play a sound on a camera's own speaker, one at a time."""

import tempfile
import threading
from pathlib import Path

from .shared import SharedCamera


class SpeakerRefusedError(Exception):
    """The camera should not play this now."""


class Speaker:
    def __init__(self, camera: SharedCamera, min_battery: int) -> None:
        self._camera = camera
        self._min_battery = min_battery
        self._lock = threading.Lock()
        self._turn = threading.Lock()
        self._current: threading.Event | None = None

    def play(self, sound: bytes) -> None:
        """Play a sound file to its end. A newer one, or stop, cuts it short."""
        battery = self._camera.battery
        if battery is not None and battery < self._min_battery:
            raise SpeakerRefusedError(
                f"The battery is at {battery}%, too low to play sounds"
            )
        cut = threading.Event()
        with self._lock:
            if self._current:
                self._current.set()
            self._current = cut
        # A folder, because Windows lets nobody else open a temporary file.
        with self._turn, tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sound.ogg"
            path.write_bytes(sound)
            if not cut.is_set():
                self._camera.speak(path, cut)

    def stop(self) -> None:
        with self._lock:
            if self._current:
                self._current.set()
