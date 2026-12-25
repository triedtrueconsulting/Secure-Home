"""Turn one camera's clips into a video stream that never stops.

Frigate expects a camera that is always on. Between clips it gets a plain gray
picture. Clips are played in real time, one at a time.
"""

import contextlib
import logging
import math
import queue
import subprocess
import threading
import time
from collections.abc import Iterator

from .clips import Clip, ClipStore
from .live import LiveView
from .stream import LiveStream

logger = logging.getLogger(__name__)

# Frigate ignores motion while it adjusts to a sudden change of the whole
# picture, so hold the first frame before anything in the clip moves.
SETTLE_SECONDS = 3
# Long enough for Frigate to end the objects of one clip before the next.
GAP_SECONDS = 6
# How often to look for a new recording between clips, and so how late it can start.
IDLE_FPS = 5
# The gray picture never changes, so one a second saves most of the work, here and in
# Frigate. Do not go much lower: Frigate restarts a camera that shows nothing for 20
# seconds.
IDLE_SECONDS = 1
# ffmpeg needs over 20 frames to open the stream, so a new viewer gets every one.
OPENING_SECONDS = 15
# A clock that was set, or a computer that slept, must not reach the video's times.
CLOCK_BEHIND_SECONDS = 0.5
CLOCK_AHEAD_SECONDS = 5
SLEPT_SECONDS = 60
# The times in the video start over after this long.
TIMES_WRAP_SECONDS = 2**33 / 90000
CHUNK = 188 * 64
# About 20 seconds of video. A viewer that falls further behind is dropped.
VIEWER_BACKLOG = 1000


class ClockJump(Exception):
    """The clock was set, or the computer slept."""


class VideoClock:
    """Gives the video times that go on when the encoder starts again.

    Frigate fills a leap in the times with copies of the picture, and takes times that
    start over for a leap of 13 hours. That needs more memory than any computer has.
    """

    def __init__(self) -> None:
        self._skipped = 0.0
        self._checked_at = time.monotonic()
        self._ahead = 0.0

    def start(self) -> float:
        """Where the times of a new encoder begin."""
        self._checked_at = now = time.monotonic()
        self._ahead = time.time() - now
        return (now - self._skipped) % TIMES_WRAP_SECONDS

    def check(self) -> None:
        """Raise ClockJump if the encoder, which goes by the clock, must start again."""
        now = time.monotonic()
        gap, self._checked_at = now - self._checked_at, now
        moved = time.time() - now - self._ahead
        if gap > SLEPT_SECONDS:
            self._skipped += gap
            raise ClockJump
        if not -CLOCK_BEHIND_SECONDS < moved < CLOCK_AHEAD_SECONDS:
            raise ClockJump


class Player(threading.Thread):
    def __init__(
        self,
        name: str,
        store: ClipStore,
        width: int,
        height: int,
        fps: int,
        stopping: threading.Event,
        turns: threading.Semaphore,
        live: LiveView | None = None,
    ) -> None:
        super().__init__(name=f"play-{name}", daemon=True)
        self.camera_name = name
        self._store = store
        self._width = width
        self._height = height
        self._fps = fps
        self._stopping = stopping
        # Shared by all cameras, to limit how many play a clip at the same time.
        self._turns = turns
        self._live = live
        self._viewers: set[queue.Queue[bytes | None]] = set()
        self._viewers_lock = threading.Lock()
        self._opened_at = -math.inf
        self._frame_size = width * height * 3 // 2
        luma = width * height
        self._idle_frame = b"\x40" * luma + b"\x80" * (self._frame_size - luma)
        self._next_frame_at = 0.0
        self._clock = VideoClock()

    def watch(self) -> Iterator[bytes]:
        """Yield the live MPEG-TS stream to one viewer."""
        viewer: queue.Queue[bytes | None] = queue.Queue(VIEWER_BACKLOG)
        with self._viewers_lock:
            self._viewers.add(viewer)
            self._opened_at = time.monotonic()
        try:
            while (chunk := viewer.get()) is not None:
                yield chunk
        finally:
            with self._viewers_lock:
                self._viewers.discard(viewer)

    def run(self) -> None:
        while not self._stopping.is_set():
            encoder = self._start_encoder()
            reader = threading.Thread(
                target=self._broadcast, args=(encoder,), daemon=True
            )
            reader.start()
            try:
                self._next_frame_at = time.monotonic()
                while not self._stopping.is_set():
                    self._play_next(encoder)
            except ClockJump:
                logger.info("%s: the clock moved, starting anew", self.camera_name)
            except BrokenPipeError:
                logger.error("%s: video encoder stopped, restarting", self.camera_name)
                self._stopping.wait(5)
            # Without this thread Frigate would never see the camera again.
            except Exception:
                logger.exception("%s: playing stopped, restarting", self.camera_name)
                self._stopping.wait(5)
            finally:
                encoder.kill()
                with contextlib.suppress(BrokenPipeError):
                    encoder.stdin.close()
                encoder.wait()
                reader.join()

    def _play_next(self, encoder: subprocess.Popen) -> None:
        for number in range(GAP_SECONDS * IDLE_FPS):
            opening = time.monotonic() - self._opened_at < OPENING_SECONDS
            if opening or number % (IDLE_SECONDS * IDLE_FPS) == 0:
                self._send(encoder, self._idle_frame, IDLE_FPS)
            else:
                self._wait(IDLE_FPS)
            if self._play_recording(encoder):
                return
        # With nobody watching, keep the clips until Frigate is back.
        if not self._viewers:
            return
        clips = self._store.pending_clips()
        # Without a free turn, send more idle pictures and ask again after them.
        if clips and self._turns.acquire(blocking=False):
            try:
                self._store.finish(clips[0], self._play(encoder, clips[0]))
            finally:
                self._turns.release()

    def _play_recording(self, encoder: subprocess.Popen) -> bool:
        """Show what is being recorded now, if anything, while it comes in."""
        if not self._live or not self._viewers or not self._turns.acquire(False):
            return False
        try:
            stream = self._live.take_recording()
            if stream is None:
                return False
            try:
                stream.played_at = self._play(encoder, stream)
            finally:
                stream.taken.set()
            return True
        finally:
            self._turns.release()

    def _play(self, encoder: subprocess.Popen, clip: Clip | LiveStream) -> float | None:
        if isinstance(clip, LiveStream):
            chunks = clip.read(from_start=True)
            first = next(chunks, None)
            if first is None:
                return None  # the camera sent nothing
            name = "live video"
            decoder = self._start_decoder("pipe:0", int(clip.started_at))
            threading.Thread(
                target=self._feed, args=(decoder, first, chunks), daemon=True
            ).start()
        else:
            name = clip.filename
            decoder = self._start_decoder(
                str(self._store.pending / clip.filename), clip.start
            )
        played_at = None
        try:
            while len(frame := decoder.stdout.read(self._frame_size)) == (
                self._frame_size
            ):
                if played_at is None:
                    for _ in range(SETTLE_SECONDS * self._fps):
                        self._send(encoder, frame, self._fps)
                    played_at = time.time()
                self._send(encoder, frame, self._fps)
        finally:
            decoder.kill()
            decoder.wait()
            decoder.stdout.close()
        if played_at is None:
            logger.error("%s: could not read %s", self.camera_name, name)
        else:
            logger.info("%s: played %s", self.camera_name, name)
        return played_at

    @staticmethod
    def _feed(decoder: subprocess.Popen, first: bytes, chunks: Iterator[bytes]) -> None:
        with contextlib.suppress(OSError, ValueError), decoder.stdin:
            decoder.stdin.write(first)
            for chunk in chunks:
                decoder.stdin.write(chunk)

    def _send(self, encoder: subprocess.Popen, frame: bytes, fps: int) -> None:
        """Hand a frame to the encoder at the moment it is due."""
        self._wait(fps)
        self._clock.check()
        encoder.stdin.write(frame)

    def _wait(self, fps: int) -> None:
        self._next_frame_at += 1 / fps
        delay = self._next_frame_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        elif delay < -1:
            # Too slow to keep up: carry on from now instead of rushing.
            self._next_frame_at = time.monotonic()

    def _start_decoder(self, source: str, recorded_at: int) -> subprocess.Popen:
        size = f"{self._width}:{self._height}"
        filters = ",".join(
            [
                "setpts=PTS-STARTPTS",
                f"fps={self._fps}",
                f"scale={size}:force_original_aspect_ratio=decrease",
                f"pad={size}:(ow-iw)/2:(oh-ih)/2",
                # The real time of recording, since Frigate shows the time of playback.
                rf"drawtext=text='RECORDED %{{pts\:localtime\:{recorded_at}}}'"
                ":font=DejaVu Sans:fontsize=h/36:x=w-tw-10:y=h-th-10"
                ":fontcolor=white:box=1:boxcolor=black:boxborderw=6",
                "format=yuv420p",
            ]
        )
        return subprocess.Popen(
            ["ffmpeg", "-loglevel", "error"]
            # One thread keeps up easily, and needs a third less memory.
            + ["-threads", "1"]
            # Enough to recognize the video. The default would hold up a live one.
            + ["-probesize", "500000", "-analyzeduration", "1000000"]
            + ["-i", source]
            + ["-map", "0:v:0", "-vf", filters, "-f", "rawvideo", "pipe:1"],
            stdin=subprocess.PIPE if source == "pipe:0" else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        )

    def _start_encoder(self) -> subprocess.Popen:
        return subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "yuv420p"]
            # Frames arrive at two speeds, so time them by the clock in milliseconds.
            + ["-s", f"{self._width}x{self._height}", "-framerate", "1000"]
            + ["-use_wallclock_as_timestamps", "1", "-i", "pipe:0"]
            + ["-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "superfast"]
            + ["-threads", "1"]
            + ["-tune", "zerolatency", "-crf", "21", "-g", "600"]
            + ["-force_key_frames", "expr:gte(t,n_forced*2)"]
            + ["-output_ts_offset", f"{self._clock.start():.3f}"]
            + ["-f", "mpegts", "-flush_packets", "1", "pipe:1"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def _broadcast(self, encoder: subprocess.Popen) -> None:
        while chunk := encoder.stdout.read1(CHUNK):
            with self._viewers_lock:
                for viewer in list(self._viewers):
                    try:
                        viewer.put_nowait(chunk)
                    except queue.Full:
                        logger.warning("%s: dropped a slow viewer", self.camera_name)
                        self._drop(viewer)
        encoder.stdout.close()
        with self._viewers_lock:
            for viewer in list(self._viewers):
                self._drop(viewer)

    def _drop(self, viewer: queue.Queue[bytes | None]) -> None:
        self._viewers.discard(viewer)
        while not viewer.empty():
            viewer.get_nowait()
        viewer.put_nowait(None)
