"""Talk to one Tapo battery camera over the local network, using pytapo."""

import asyncio
import contextlib
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pytapo import Tapo
from pytapo.media_stream._utils import StreamType
from pytapo.media_stream.downloader import Downloader
from pytapo.media_stream.talk import Talk
from pytapo.transport.pytapo.pytapo import pyTapo

from .clips import Clip

logger = logging.getLogger(__name__)

# The measured clock error varies by a second or two between checks. Clips are
# further apart than this, so a clip is never taken twice because of it.
SAME_CLIP_SECONDS = 10
CLOCK_WARNING_SECONDS = 120
DISCONNECTED = "disconnected"
# The speaker of a C425 swallows more than the first second, according to pytapo.
SPEAKER_WARM_UP_SECONDS = 2
STOP_CHECK_SECONDS = 0.1
# Only a connection to the control port wakes a sleeping camera. The video port does
# not even answer until then, and the camera sleeps again seconds after the last use.
CONTROL_PORT = 443
KNOCK_TRIES = 4
KNOCK_SECONDS = 4
SIGNED_IN_SECONDS = 10
# The video port can open a moment after the camera woke up.
VIDEO_PORT_TRIES = 6
VIDEO_PORT_PAUSE_SECONDS = 1


class DownloadError(Exception):
    """The camera answered but did not deliver a complete clip."""


class CameraBusyError(Exception):
    """The camera is serving another viewer, such as the Tapo app."""


class OldLoginError(Exception):
    """Something at the camera's address asked for the login that gives away too much."""


def knock(host: str, tries: int = KNOCK_TRIES) -> None:
    """Wake the camera, or raise OSError if nothing answers at its address.

    Being connected is not enough. In the Windows app, something in between can take
    the connection before it has reached the camera.
    """
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    for number in range(1, tries + 1):
        # Longer each time, for a slow camera behind a weak Wi-Fi extender
        seconds = KNOCK_SECONDS + 2 * (number - 1)
        try:
            with (
                socket.create_connection((host, CONTROL_PORT), seconds) as plain,
                context.wrap_socket(plain),
            ):
                return
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError):
            # Taken and dropped again without a word: that was not the camera.
            if number == tries:
                raise
            time.sleep(1)
        except ssl.SSLError:
            return  # it answered, and only wants older encryption than this one
        except OSError:
            if number == tries:
                raise
            time.sleep(1)


_offers_safe_login = pyTapo._isSecureConnection


def _insist_on_safe_login(transport: pyTapo) -> bool:
    """Never fall back to the old login.

    It sends an unsalted hash of the Tapo account's password to whatever answers at
    the camera's address, which can be another device on the Wi-Fi. With the newer
    login, the camera has to show first that it knows the password.
    """
    if not _offers_safe_login(transport):
        transport.isSecureConnectionCached = None  # ask again next time
        raise OldLoginError(
            "The camera did not offer the safe login, so no password was sent. "
            "If this keeps happening, update the camera in the Tapo app"
        )
    return True


pyTapo._isSecureConnection = _insist_on_safe_login


def find_value(data: Any, key: str) -> Any:
    """Find a key at any depth, because its place differs between firmwares."""
    if isinstance(data, dict):
        if key in data:
            return data[key]
        data = list(data.values())
    if isinstance(data, list):
        for item in data:
            if (found := find_value(item, key)) is not None:
                return found
    return None


class TapoCamera:
    def __init__(self, host: str, password: str) -> None:
        # Battery models have no separate camera account. They take "admin"
        # and the password of the Tapo account that owns them.
        self._tapo = Tapo(host, "admin", password, cloudPassword=password)
        self._signed_in_at: float | None = time.monotonic()
        self._searched_to: date | None = None
        self._clock_error = 0

    @classmethod
    def reach(cls, host: str, password: str) -> "TapoCamera":
        """Wake it first: pytapo takes a camera that sleeps for an older kind."""
        knock(host)
        return cls(host, password)

    def wake(self) -> None:
        """Sign in again, which wakes the camera, unless that was only just done."""
        at = self._signed_in_at
        if at is None or time.monotonic() - at > SIGNED_IN_SECONDS:
            self._tapo.getBasicInfo()
            self._signed_in_at = time.monotonic()

    def battery_percent(self) -> int | None:
        value = find_value(self._tapo.getBasicInfo(), "battery_percent")
        return None if value is None else int(value)

    def clips_since(self, cursor: int) -> list[Clip]:
        """List finished recordings that started after the cursor, oldest first.

        The cursor and the clips use real time. The camera's own clock can be far
        off, because it cannot correct itself without internet.
        """
        self._measure_clock_error()
        clips = set()
        today = datetime.fromtimestamp(time.time() - self._clock_error).date()
        day = datetime.fromtimestamp(cursor - self._clock_error).date()
        if self._searched_to and self._searched_to <= today:
            # Every day searched keeps the camera awake longer, so skip the days
            # already seen to be empty. Yesterday may still gain a late clip.
            day = max(day, self._searched_to - timedelta(days=1))
        while day <= today:
            for item in self._tapo.getRecordings(day.strftime("%Y%m%d")):
                for recording in item.values():
                    clips.add(
                        Clip(
                            int(recording["startTime"]) + self._clock_error,
                            int(recording["endTime"]) + self._clock_error,
                            self._clock_error,
                        )
                    )
            day += timedelta(days=1)

        # The camera refuses, or cuts short, a clip it has only just closed.
        settled = time.time() - Downloader.FRESH_RECORDING_TIME_SECONDS
        new = sorted(c for c in clips if c.start > cursor + SAME_CLIP_SECONDS)
        if not new:
            self._searched_to = today
        return [clip for clip in new if clip.end < settled]

    def _measure_clock_error(self) -> None:
        # pytapo measures this once and keeps it, but the clock can change later.
        self._tapo.timeCorrection = False
        self._clock_error = int(self._tapo.getTimeCorrection())
        if abs(self._clock_error) > CLOCK_WARNING_SECONDS:
            logger.warning(
                "%s: the camera's clock is off by %s seconds. Clip times are "
                "corrected, but clips from before the clock changed can be missed",
                self._tapo.host,
                self._clock_error,
            )

    def download(self, clip: Clip, folder: Path) -> Path:
        path = folder / clip.filename
        path.unlink(missing_ok=True)
        # pytapo asks for this again inside its event loop, where only the
        # cached answer works.
        self._tapo.getUserID()
        action = asyncio.run(self._download(clip, path))
        if path.exists() and path.stat().st_size:
            return path
        if action == "Camera busy":
            raise CameraBusyError("The camera is in use by another viewer")
        raise DownloadError(f"Download ended with '{action}'")

    async def _download(self, clip: Clip, path: Path) -> str:
        action = "no answer"
        downloader = Downloader(
            self._tapo,
            clip.start - self._clock_error,
            clip.end - self._clock_error,
            self._clock_error,
            outputDirectory=str(path.parent),
            fileName=path.name,
            window_size=50,
            stall_timeout=30,
        )
        async for status in downloader.download():
            action = status["currentAction"]
        return action

    def request(self, requests: dict[str, dict]) -> dict[str, dict]:
        """Ask several things in one message. Answers the camera refused are left out."""
        replies = self._tapo.executeFunction(
            "multipleRequest",
            {
                "requests": [
                    {"method": method, "params": params}
                    for method, params in requests.items()
                ]
            },
        )
        return {
            reply["method"]: reply.get("result") or {}
            for reply in replies
            if reply.get("error_code") == 0 and reply.get("method") in requests
        }

    def live(
        self, write: Callable[[bytes], object], seconds: float, small: bool = False
    ) -> None:
        """Pass live MPEG-TS video to write until the time is up.

        A small picture gives the camera less to send, which saves its battery.
        """
        self.wake()
        received = False

        def pass_on(chunk: bytes) -> None:
            nonlocal received
            received = True
            write(chunk)

        for left in reversed(range(VIDEO_PORT_TRIES)):
            try:
                # This may ask the camera something, which can't be done inside
                # asyncio.run.
                session = self._tapo.getMediaSession(StreamType.Stream)
                return asyncio.run(self._live(session, pass_on, seconds, small))
            except (
                ConnectionRefusedError,
                ConnectionResetError,
                asyncio.IncompleteReadError,
            ):
                if received or not left:
                    raise
                time.sleep(VIDEO_PORT_PAUSE_SECONDS)

    async def _live(
        self,
        session,
        write: Callable[[bytes], object],
        seconds: float,
        small: bool,
    ) -> None:
        # The Tapo protocol has these two names for a camera's two live videos,
        # whatever size they really are.
        size = "VGA" if small else "HD"
        preview = {"audio": ["default"], "channels": [0], "resolutions": [size]}
        payload = {
            "type": "request",
            "seq": 1,
            "params": {"preview": preview, "method": "get"},
        }
        received = False
        session.set_window_size(50)
        # pytapo takes the sound out of every piece, which nobody uses here. Its
        # reader also gives up on some streams, and that would end the recording.
        session._find_audio = lambda reader, data: None
        try:
            async with asyncio.timeout(seconds), session:
                self._notice_disconnect(session)
                async for reply in session.transceive(json.dumps(payload)):
                    if reply.mimetype == "video/mp2t":
                        received = True
                        try:
                            write(reply.plaintext)
                        except OSError:
                            return  # the viewer left
                    elif reply.mimetype == DISCONNECTED:
                        raise ConnectionError("The connection to the camera broke off")
                    elif reply.mimetype == "application/json":
                        self._check_live_reply(json.loads(reply.plaintext))
        except TimeoutError:
            if not received:
                raise
        if not received:
            raise DownloadError("The camera sent no live video")

    @staticmethod
    def _notice_disconnect(session) -> None:
        """Say so at once when the camera hangs up. pytapo waits 10 seconds more."""

        def hung_up(_task: asyncio.Task) -> None:
            ending = SimpleNamespace(
                session=None, encrypted=False, mimetype=DISCONNECTED, plaintext=b""
            )
            for waiting in (session._sessions, session._sequence_numbers):
                for queue in waiting.values():
                    with contextlib.suppress(asyncio.QueueFull):
                        queue.put_nowait(ending)

        session._response_handler_task.add_done_callback(hung_up)

    @staticmethod
    def _check_live_reply(reply: dict) -> None:
        code = (reply.get("params") or {}).get("error_code")
        if code in Downloader.BUSY_ERROR_CODES:
            raise CameraBusyError("The camera is in use by another viewer")
        if code:
            raise DownloadError(f"The camera refused live view (error {code})")

    def speak(
        self, sound: Path, stop: threading.Event, on_open: Callable[[], object]
    ) -> None:
        """Play a sound file on the camera's speaker, until it ends or stop is set.

        on_open is called once the speaker has its own connection. From then on the
        login is free for other things.
        """
        asyncio.run(self._speak(sound, stop, on_open))

    async def _speak(
        self, sound: Path, stop: threading.Event, on_open: Callable[[], object]
    ) -> None:
        async def play() -> None:
            async with Talk(self._tapo) as talk:
                on_open()
                await talk.play(str(sound), lead_in_seconds=SPEAKER_WARM_UP_SECONDS)

        playing = asyncio.create_task(play())
        while not (await asyncio.wait({playing}, timeout=STOP_CHECK_SECONDS))[0]:
            if stop.is_set():
                playing.cancel()
        if not playing.cancelled():
            playing.result()  # raises what went wrong, if anything

    def close(self) -> None:
        self._signed_in_at = None
        self._tapo.close()
