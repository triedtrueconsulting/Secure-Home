"""Serve each camera's clips at /<name>.ts, live video at /live/<name>.ts, /status, and /motion.

A sound file sent to /speak/<name> plays on that camera's speaker.
"""

import contextlib
import ipaddress
import json
import logging
import re
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .camera import CameraBusyError
from .clips import ClipStore
from .collector import Collector
from .live import LiveRefusedError, LiveView
from .motion import MotionBoard
from .player import Player
from .settings import Caretaker
from .speaker import Speaker, SpeakerRefusedError
from .transfers import Transfers

logger = logging.getLogger(__name__)


MOTION_PATH = re.compile(r"/motion\?after=(\d{1,15})&wait=(\d{1,2})")
MAX_SOUND_BYTES = 2_000_000


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        players: dict[str, Player],
        collectors: dict[str, Collector],
        stores: dict[str, ClipStore],
        caretakers: dict[str, Caretaker],
        live_views: dict[str, LiveView],
        board: MotionBoard | None = None,
        speakers: dict[str, Speaker] | None = None,
        transfers: dict[str, Transfers] | None = None,
    ) -> None:
        super().__init__(address, Handler)
        self.players = players
        self.collectors = collectors
        self.stores = stores
        self.caretakers = caretakers
        self.live_views = live_views
        self.board = board or MotionBoard()
        self.speakers = speakers or {}
        self.transfers = transfers or {}


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    # A viewer that stops reading must not hold its thread forever.
    timeout = 30

    def do_GET(self) -> None:
        if self.path == "/status":
            self._send_status()
        elif match := MOTION_PATH.fullmatch(self.path):
            # Answers as soon as there is something to tell.
            notices = self.server.board.after(int(match[1]), int(match[2]))
            with contextlib.suppress(ConnectionError):  # gave up waiting
                self._send_json(notices)
        elif live_view := self.server.live_views.get(
            self.path.removeprefix("/live/")
            .removesuffix("?recording")
            .removesuffix(".ts")
        ):
            only_recording = self.path.endswith("?recording")
            self._send_live(
                live_view.watch_recording if only_recording else live_view.watch
            )
        elif player := self.server.players.get(
            self.path.removeprefix("/").removesuffix(".ts")
        ):
            self._send_video(player)
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        """Answers when the sound has ended."""
        length = int(self.headers.get("Content-Length") or 0)
        if not (speaker := self._speaker()):
            return
        # A web page cannot send this type without asking first, and is refused then.
        if self.headers.get("Content-Type") != "audio/ogg":
            self.send_error(415)
        elif not 0 < length <= MAX_SOUND_BYTES:
            self.send_error(413)
        else:
            self._speak(speaker, self.rfile.read(length))

    def do_DELETE(self) -> None:
        if speaker := self._speaker():
            speaker.stop()
            self._send_json({})

    def _speaker(self) -> Speaker | None:
        speaker = self.server.speakers.get(self.path.removeprefix("/speak/"))
        # Frigate on another computer may read the video, but not make noise.
        if not ipaddress.ip_address(self.client_address[0]).is_loopback:
            self.send_error(403)
        elif speaker is None or not self.path.startswith("/speak/"):
            self.send_error(404)
        else:
            return speaker
        return None

    def _speak(self, speaker: Speaker, sound: bytes) -> None:
        try:
            speaker.play(sound)
        except (CameraBusyError, SpeakerRefusedError) as error:
            self.send_error(503, explain=str(error))
        # pytapo raises plain Exception for most camera errors
        except Exception as error:
            logger.warning("Could not play a sound: %r", error)
            self.send_error(502, explain="The camera did not play the sound")
        else:
            self._send_json({})

    def _send_status(self) -> None:
        caretakers, transfers = self.server.caretakers, self.server.transfers
        live_views = self.server.live_views
        status = {
            name: {
                "battery": collector.battery,
                "clips_waiting": len(self.server.stores[name].pending_clips()),
                "failed_checks_in_a_row": collector.failures,
                "online": collector.online,
                "silent_minutes": round(collector.silent_seconds() / 60),
                "video_problem": live_views[name].problem
                if name in live_views
                else None,
                "video_failures": live_views[name].failures
                if name in live_views
                else 0,
                "warnings": caretakers[name].warnings
                + (live_views[name].warnings() if name in live_views else []),
                "camera": caretakers[name].state,
                "camera_checked_minutes_ago": caretakers[name].minutes_since_check(),
                "transfers": transfers[name].summary() if name in transfers else None,
                "recording": live_views[name].last_recording
                if name in live_views
                else None,
                "recording_now": name in live_views and live_views[name].is_recording(),
            }
            for name, collector in self.server.collectors.items()
        }
        self._send_json(status)

    def _send_json(self, data: dict | list) -> None:
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_live(self, watch: Callable[[Callable[[bytes], object]], None]) -> None:
        started = False

        def write(chunk: bytes) -> None:
            nonlocal started
            if not started:
                started = True
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
            self.wfile.write(chunk)

        try:
            watch(write)
        # pytapo raises plain Exception for most camera errors
        except Exception as error:
            if started:
                logger.info("Live view ended: %s", error or type(error).__name__)
            elif isinstance(error, (CameraBusyError, LiveRefusedError)):
                self.send_error(503, explain=str(error))
            else:
                logger.warning("Live view failed: %r", error)
                text = "The camera did not answer"
                if isinstance(error, OSError):
                    text += ". If it is asleep, its Wi-Fi may be too weak to wake it"
                self.send_error(502, explain=text)

    def _send_video(self, player: Player) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.end_headers()
        try:
            for chunk in player.watch():
                self.wfile.write(chunk)
        except (ConnectionError, TimeoutError):
            pass

    def log_message(self, format: str, *args) -> None:
        pass
