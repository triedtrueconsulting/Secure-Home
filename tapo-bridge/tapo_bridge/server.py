"""Serve each camera's clips at /<name>.ts, live view at /live/<name>.ts and /status."""

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .camera import CameraBusyError
from .clips import ClipStore
from .collector import Collector
from .live import LiveRefusedError, LiveView
from .player import Player
from .settings import Caretaker

logger = logging.getLogger(__name__)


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
    ) -> None:
        super().__init__(address, Handler)
        self.players = players
        self.collectors = collectors
        self.stores = stores
        self.caretakers = caretakers
        self.live_views = live_views


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    # A viewer that stops reading must not hold its thread forever.
    timeout = 30

    def do_GET(self) -> None:
        if self.path == "/status":
            self._send_status()
        elif live_view := self.server.live_views.get(
            self.path.removeprefix("/live/").removesuffix(".ts")
        ):
            self._send_live(live_view)
        elif player := self.server.players.get(
            self.path.removeprefix("/").removesuffix(".ts")
        ):
            self._send_video(player)
        else:
            self.send_error(404)

    def _send_status(self) -> None:
        caretakers = self.server.caretakers
        status = {
            name: {
                "battery": collector.battery,
                "clips_waiting": len(self.server.stores[name].pending_clips()),
                "failed_checks_in_a_row": collector.failures,
                "warnings": caretakers[name].warnings,
                "camera": caretakers[name].state,
                "camera_checked_minutes_ago": caretakers[name].minutes_since_check(),
            }
            for name, collector in self.server.collectors.items()
        }
        body = json.dumps(status).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_live(self, live_view: LiveView) -> None:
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
            live_view.watch(write)
        # pytapo raises plain Exception for most camera errors
        except Exception as error:
            if started:
                logger.info("Live view ended: %s", error or type(error).__name__)
            elif isinstance(error, (CameraBusyError, LiveRefusedError)):
                self.send_error(503, explain=str(error))
            else:
                logger.warning("Live view failed: %r", error)
                self.send_error(502, explain="The camera did not answer")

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
