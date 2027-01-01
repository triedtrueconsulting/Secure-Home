"""Live video, opened once per camera and used for everything.

The same video goes to the recording, to Frigate and to whoever is watching.
Limits keep it from draining the battery.
"""

import contextlib
import logging
import re
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from .camera import CameraBusyError, DownloadError
from .clips import Clip, ClipStore
from .shared import SharedCamera
from .stream import LiveStream
from .video import describe, save

logger = logging.getLogger(__name__)

MAX_SECONDS = 120
HOURLY_SECONDS = 600
# Animals can wake a camera all night, and a person may come right after them. So
# after this many recordings within an hour they get shorter, but never stop.
LONG_RECORDINGS = 3
SHORT_SECONDS = 15
# Only a camera that is running low also leaves some time between them.
LOW_BATTERY = 50
LOW_BATTERY_GAP_SECONDS = 60
# A weak connection can fail or break off while something is happening. Then start
# again, for whatever is left of the time.
RETRY_SECONDS = 1
MAX_TRIES = 4
RETRY_FOR_SECONDS = 30
MAX_RESUMES = 3
MIN_RESUME_SECONDS = 5
# With less than this, a recording that could not be saved was too big.
FULL_BYTES = 50_000_000
# After a camera didn't send its smaller picture, don't lose time asking for it again.
REFUSED_SECONDS = 24 * 3600


class LiveRefusedError(Exception):
    """Opening the live view now would cost too much battery."""


class LiveView:
    def __init__(
        self,
        camera: SharedCamera,
        min_battery: int,
        store: ClipStore,
        record_seconds: int = 30,
        max_bytes: int | None = None,
        on_recorded: Callable[[], object] = lambda: None,
        on_failed: Callable[[str], object] = lambda reason: None,
        quality: str = "full",
    ) -> None:
        self._camera = camera
        self._min_battery = min_battery
        self._store = store
        self._record_seconds = record_seconds
        self._max_bytes = max_bytes
        self._on_recorded = on_recorded
        self._on_failed = on_failed
        self._quality = quality
        self._refused_at: float | None = None
        # Picture size and data of the newest recording, to see what a setting does
        self.last_recording: dict[str, Any] | None = None
        # Why the newest try brought no video, and how many in a row didn't
        self.problem: str | None = None
        self.failures = 0
        self._resumes = 0
        self._sessions: deque[tuple[float, float]] = deque()
        self._recordings: deque[float] = deque()
        self._lock = threading.Lock()
        self._stream: LiveStream | None = None
        self._until = 0.0
        self._viewers = 0
        self._recording = False
        self._wanted = 0.0
        # When the recording may end, while viewers may stay longer
        self._record_until = 0.0
        self._save_leftovers()

    def _save_leftovers(self) -> None:
        """Keep what was being recorded when the power went out."""
        for path in self._store.incoming.glob("live-*.ts"):
            started = int(path.stem.removeprefix("live-")) // 10**9
            clip = Clip(started, max(int(path.stat().st_mtime), started + 1))
            finished = self._store.incoming / clip.filename
            if path.stat().st_size and save(path, finished):
                self._store.add(finished, clip)
            path.unlink()
        # A copy from the card that was cut short is fetched again.
        for path in self._store.incoming.iterdir():
            path.unlink()

    def seconds_left(self) -> float:
        """How long a view may last now, given the past hour's use."""
        now = time.monotonic()
        with self._lock:
            while self._sessions and self._sessions[0][0] < now - 3600:
                self._sessions.popleft()
            used = sum(seconds for _, seconds in self._sessions)
        return min(MAX_SECONDS, HOURLY_SECONDS - used)

    def _battery_problem(self) -> str | None:
        battery = self._camera.battery
        if battery is not None and battery < self._min_battery:
            return f"The battery is at {battery}%, live view is off"
        return None

    def is_recording(self) -> bool:
        return self._recording

    def warnings(self) -> list[str]:
        if self._refused_small():
            return [
                "The camera did not send its smaller picture, so it records in full "
                "quality"
            ]
        return []

    def _refused_small(self) -> bool:
        at = self._refused_at
        return at is not None and time.monotonic() - at < REFUSED_SECONDS

    def _wants_small(self) -> bool:
        if self._quality == "full" or self._refused_small():
            return False
        battery = self._camera.battery
        low = battery is not None and battery <= LOW_BATTERY
        return self._quality == "low" or low

    def watch_recording(self, write: Callable[[bytes], object]) -> None:
        """Send what is being recorded now to write. This never wakes the camera."""
        with self._lock:
            stream = self._stream if self._recording else None
        if stream is None:
            raise LiveRefusedError("The recording has already ended")
        self._pass_on(stream, write, MAX_SECONDS)

    def watch(self, write: Callable[[bytes], object]) -> None:
        """Send live video to write until the time is up or write fails."""
        if problem := self._battery_problem():
            raise LiveRefusedError(problem)
        seconds = self.seconds_left()
        if seconds < 1:
            raise LiveRefusedError(
                f"Live view was used for {HOURLY_SECONDS // 60} minutes in the past "
                "hour. Try again later, to save the battery"
            )
        started = time.monotonic()
        with self._lock:
            self._viewers += 1
            stream = self._open(seconds)
        try:
            self._pass_on(stream, write, seconds)
        finally:
            ended = time.monotonic()
            with self._lock:
                self._viewers -= 1
                self._sessions.append((ended, ended - started))

    @staticmethod
    def _pass_on(
        stream: LiveStream, write: Callable[[bytes], object], seconds: float
    ) -> None:
        until = time.monotonic() + seconds
        try:
            for chunk in stream.read():
                write(chunk)
                if time.monotonic() >= until:
                    break
        except OSError:
            pass  # the viewer left
        if stream.error and stream.started_at is None:
            raise stream.error

    # Recording what woke the camera

    def record(self) -> str | None:
        """Start recording, or return the reason for not doing so."""
        if not self._record_seconds:
            return "Recording from live video is turned off"
        if problem := self._battery_problem():
            return problem
        if self._max_bytes and not self._store.make_room(self._max_bytes):
            return "Too many clips are waiting for Frigate"
        now = time.monotonic()
        with self._lock:
            while self._recordings and self._recordings[0] < now - 3600:
                self._recordings.popleft()
            seconds = self._record_seconds
            if len(self._recordings) >= LONG_RECORDINGS:
                battery = self._camera.battery
                low = battery is not None and battery <= LOW_BATTERY
                if low and now - self._recordings[-1] < LOW_BATTERY_GAP_SECONDS:
                    return "Another recording was just made, and the battery is low"
                seconds = min(seconds, SHORT_SECONDS)
            self._record_until = now + seconds
            self._resumes = 0
            if not self._start_recording(seconds):
                return "There is no room left on this computer"
            self._recordings.append(now)
        return None

    def _start_recording(self, seconds: float) -> bool:
        """Call with the lock held."""
        self._recording = True
        try:
            self._open(seconds)
        except OSError as error:  # the drive is full
            self._recording = False
            logger.error("Could not record: %s", error)
        return self._recording

    def take_recording(self) -> LiveStream | None:
        """The video being recorded now, for Frigate.

        Whoever takes it plays all of it, notes when in played_at, and sets taken.
        """
        with self._lock:
            if self._recording and self._stream and not self._stream.taken:
                self._stream.taken = threading.Event()
                return self._stream
        return None

    # The one connection to the camera

    def _open(self, seconds: float) -> LiveStream:
        """Join the open video, or start one. Call with the lock held."""
        now = time.monotonic()
        if self._stream:
            self._until = max(self._until, now + seconds)
            return self._stream
        # The time counts from the first picture. Waking up takes a moment.
        self._until = 0.0
        self._wanted = seconds
        path = self._store.incoming / f"live-{time.time_ns()}.ts"
        self._stream = LiveStream(path)
        threading.Thread(target=self._run, args=(self._stream,), daemon=True).start()
        return self._stream

    def _run(self, stream: LiveStream) -> None:
        def write(chunk: bytes) -> None:
            now = time.monotonic()
            if stream.started_at is None:
                self._until = max(self._until, now + self._wanted)
                if self._recording and not self._resumes:
                    self._record_until = now + self._wanted
            stream.write(chunk)
            if now >= self._until or not (self._recording or self._viewers):
                raise BrokenPipeError  # makes the camera go back to sleep

        stream.small = self._wants_small()
        give_up = time.monotonic() + RETRY_FOR_SECONDS
        error = self._receive(write, stream.small)
        for number in range(1, MAX_TRIES):
            if not error or time.monotonic() > give_up:
                break
            if not self._try_again(stream, error):
                break
            time.sleep(RETRY_SECONDS * number)
            # In full quality now, because a large picture is better than none.
            refused = stream.small and isinstance(error, DownloadError)
            stream.small = False
            error = self._receive(write, small=False)
            if refused and stream.started_at:
                logger.warning("The camera did not send its smaller picture")
                self._refused_at = time.monotonic()
        if stream.started_at:
            self.problem, self.failures = None, 0
        elif error and not isinstance(error, CameraBusyError):
            self.problem = str(error) or type(error).__name__
            self.failures += 1
        with self._lock:
            recording = self._recording
            self._stream, self._recording = None, False
            if recording and stream.started_at:
                self._resume(stream)
        stream.close(error)
        try:
            if recording:
                self._keep(stream)
        finally:
            stream.path.unlink(missing_ok=True)

    def _try_again(self, stream: LiveStream, error: Exception) -> bool:
        # Trying a wrong password again and again locks the camera.
        if stream.started_at or re.search("auth|suspen", str(error).lower()):
            return False
        with self._lock:
            # For a viewer only if the camera could not be reached, such as while it
            # wakes up. A missing smaller picture is not their fault either.
            unreached = self._viewers and isinstance(error, (OSError, EOFError))
            return bool(self._recording or stream.small or unreached)

    def _receive(
        self, write: Callable[[bytes], object], small: bool
    ) -> Exception | None:
        try:
            self._camera.live(write, MAX_SECONDS, small)
        # pytapo raises plain Exception for most camera errors
        except Exception as problem:
            return problem
        return None

    def _resume(self, broken: LiveStream) -> None:
        """Go on in a new recording if this one broke off. Call with the lock held."""
        left = self._record_until - time.monotonic()
        length = time.time() - broken.started_at
        if left < MIN_RESUME_SECONDS or length > MAX_SECONDS - MIN_RESUME_SECONDS:
            return
        if self._resumes == MAX_RESUMES:
            return
        self._resumes += 1
        logger.info("The live video broke off, starting again")
        self._start_recording(left)

    def _keep(self, stream: LiveStream) -> None:
        if stream.started_at is None:
            logger.warning("Could not record: %r", stream.error)
            if not self._resumes:  # otherwise there is a first part
                busy = isinstance(stream.error, CameraBusyError)
                self._on_failed(
                    str(stream.error) if busy else "The camera sent no live video"
                )
        else:
            clip = Clip(
                int(stream.started_at),
                max(round(stream.ended_at), int(stream.started_at) + 1),
            )
            finished = self._store.incoming / clip.filename
            if save(stream.path, finished):
                if found := describe(finished):
                    self.last_recording = found | {"small": stream.small}
                if stream.taken:
                    stream.taken.wait(MAX_SECONDS)
                self._store.add(finished, clip)
                if stream.played_at:
                    self._store.finish(clip, stream.played_at)
                logger.info("Recorded %s from live video", clip.filename)
            elif shutil.disk_usage(self._store.incoming).free < FULL_BYTES:
                self._on_failed("This computer's storage is full")
        # The camera is awake anyway, so this is the cheapest moment to check on it.
        with contextlib.suppress(Exception):
            self._on_recorded()
