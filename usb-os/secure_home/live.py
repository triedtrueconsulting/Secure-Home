"""Live view from one Tapo camera at a time, passed on from the bridge."""

import html
import logging
import re
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from http.client import HTTPResponse

from . import files

logger = logging.getLogger(__name__)

BRIDGE = "http://127.0.0.1:8710"
# The bridge answers once the camera is awake and has sent its first picture.
# A camera behind a weak Wi-Fi extender can need several tries to wake up.
ANSWER_SECONDS = 60
CHUNK = 64 * 1024

# The video is only repacked, not converted, so it takes almost no processor time.
# Without "nobuffer", which throws away the first pictures: the view would then start
# only at the camera's next complete picture, seconds later.
REPACK = ["ffmpeg", "-nostdin", "-loglevel", "error"]
REPACK += ["-probesize", "500000", "-analyzeduration", "1000000"]
REPACK += ["-f", "mpegts", "-i", "pipe:0", "-map", "0:v:0", "-c", "copy"]
REPACK += ["-movflags", "empty_moov+default_base_moof+frag_every_frame"]
REPACK += ["-flush_packets", "1", "-f", "mp4", "pipe:1"]


class LiveError(Exception):
    """Live view could not start, with a reason to show."""


class LiveProxy:
    """Shows one camera at a time: opening a second view ends the first."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: subprocess.Popen | None = None
        self._newest = 0
        # The view that somebody opened, until it ends
        self._chosen = 0
        self.problem: str | None = None

    def watch(
        self, camera: str, write: Callable[[bytes], object], by_itself: bool = False
    ) -> None:
        """Send live video to write until it ends or the viewer leaves.

        by_itself is for a view that nobody asked for. It only shows what is being
        recorded anyway, and never replaces a view that somebody opened.
        """
        with self._lock:
            if by_itself and self._chosen:
                raise LiveError("Another camera is being watched")
            self._newest += 1
            ticket = self._newest
            self._chosen = 0 if by_itself else ticket
            self.problem = None
            self._stop()
        try:
            self._show(camera, write, by_itself, ticket)
        finally:
            with self._lock:
                if self._chosen == ticket:
                    self._chosen = 0

    def _show(
        self,
        camera: str,
        write: Callable[[bytes], object],
        by_itself: bool,
        ticket: int,
    ) -> None:
        try:
            if files.PAUSED.exists():
                other = "Windows PC" if files.on_nas() else "TrueNAS"
                raise LiveError(f"The {other} runs the cameras now. Watch it there")
            source = self._ask_bridge(camera, by_itself)
        except LiveError as error:
            with self._lock:
                if ticket == self._newest:
                    self.problem = str(error)
            raise
        with self._lock:
            if ticket != self._newest:
                source.close()
                raise LiveError("Another camera was opened")
            # The video comes from a camera, so it is not opened with
            # administrator rights.
            repack = self._running = subprocess.Popen(
                REPACK,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                user="secure-home",
            )
        threading.Thread(target=_feed, args=(source, repack), daemon=True).start()
        try:
            while chunk := repack.stdout.read1(CHUNK):
                write(chunk)
        except (ConnectionError, TimeoutError):
            pass  # the viewer left
        finally:
            repack.kill()
            repack.wait()
            repack.stdout.close()

    def _stop(self) -> None:
        if self._running:
            self._running.kill()
            self._running = None

    @staticmethod
    def _ask_bridge(camera: str, by_itself: bool) -> HTTPResponse:
        address = f"{BRIDGE}/live/{camera}.ts{'?recording' if by_itself else ''}"
        try:
            return urllib.request.urlopen(address, timeout=ANSWER_SECONDS)
        except urllib.error.HTTPError as error:
            page = error.read().decode(errors="replace")
            # The bridge puts its reason after the dash on the error page.
            reason = re.search(r"Error code explanation: \d+ - (.+?)</p>", page, re.S)
            if error.code in (502, 503) and reason:
                text = html.unescape(reason[1]).strip().rstrip(".")
                raise LiveError(text) from None
            raise LiveError("Live view is not available for this camera") from None
        except OSError as error:
            logger.warning("No live view from %s: %s", camera, error)
            raise LiveError("The camera did not answer") from None


def _feed(source: HTTPResponse, repack: subprocess.Popen) -> None:
    """Pass video to ffmpeg. Closing the source lets the camera sleep again."""
    try:
        with source, repack.stdin:
            while chunk := source.read1(CHUNK):
                repack.stdin.write(chunk)
                repack.stdin.flush()
    except (OSError, ValueError):
        pass  # the view was closed, or the camera stopped answering
