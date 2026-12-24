"""Serve each camera at /<name>.ts and a status summary at /status."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .clips import ClipStore
from .collector import Collector
from .player import Player


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        players: dict[str, Player],
        collectors: dict[str, Collector],
        stores: dict[str, ClipStore],
    ) -> None:
        super().__init__(address, Handler)
        self.players = players
        self.collectors = collectors
        self.stores = stores


class Handler(BaseHTTPRequestHandler):
    server: BridgeServer
    # A viewer that stops reading must not hold its thread forever.
    timeout = 30

    def do_GET(self) -> None:
        if self.path == "/status":
            self._send_status()
        elif player := self.server.players.get(
            self.path.removeprefix("/").removesuffix(".ts")
        ):
            self._send_video(player)
        else:
            self.send_error(404)

    def _send_status(self) -> None:
        status = {
            name: {
                "battery": collector.battery,
                "clips_waiting": len(self.server.stores[name].pending_clips()),
                "failed_checks_in_a_row": collector.failures,
            }
            for name, collector in self.server.collectors.items()
        }
        body = json.dumps(status).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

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
