"""The cameras that this TrueNAS runs itself, so that the laptop can be off.

station.py keeps the laptop's own program running in a container of its own. This part
turns it on, connects the page and the phones to it as if it were the laptop, and passes
its control center on to browsers that are signed in, on a port of its own.

A laptop that handed its cameras over comes in through phone_service.py. It gets their
clips and live video from here, because a camera takes only one connection.
"""

import contextlib
import http.client
import ipaddress
import json
import re
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import center
import extras

HOST = "station"
DOOR = 18790
PORT = 8793
WANTED = "run-cameras.json"
# station.py writes its file again at least every minute.
FRESH_SECONDS = 200
CONNECT_SECONDS = 5
LOOK_SECONDS = 3
# How often to see whether a laptop also connects to cameras
RIVAL_SECONDS = 60
MAX_REQUEST = 65536
CONTROL_HOST = "127.0.0.1:8080"
CAMERA = re.compile(r"[a-z][a-z0-9_]{0,30}")
# While a Windows PC is connected, its list counts.
PC_ONLY = ("/api/cameras/add", "/api/cameras/remove", "/api/cameras/quality")
PASSED_ON = ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges")
# The control center draws its charts with styles, and plays video in the page.
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; media-src 'self' blob:; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def network_of(address: str) -> str | None:
    """The home network around an address, to look for cameras in."""
    with contextlib.suppress(ValueError):
        found = ipaddress.IPv4Address(address)
        if any(found in network for network in center.HOME_NETWORKS):
            return str(ipaddress.ip_network(f"{found}/24", strict=False))
    return None


class Station:
    def __init__(self, folder: Path, laptop: "center.Laptop") -> None:
        self._laptop = laptop
        self._former_file = folder / "former-laptop.json"
        # The laptop that was connected before this TrueNAS took over
        self._former: dict[str, Any] | None = center.read_json(self._former_file, None)
        self.rival = False
        self._changing = threading.Lock()
        # Set by center.py. Decides who may use the cameras. See standby.py
        self.standby: Any = None
        self._own_file = folder / "station-link.json"
        # The way to the camera program, also while the page shows the Windows PC
        self.own: dict[str, Any] | None = center.read_json(self._own_file, None)
        if self.own is None and laptop.link and laptop.link["address"] == HOST:
            self.keep(laptop.link)  # from before this was a file of its own

    @property
    def on(self) -> bool:
        return self._wanted().get("on") is True

    @staticmethod
    def _wanted() -> dict[str, Any]:
        told = center.read_json(extras.SHARED / WANTED, {})
        return told if isinstance(told, dict) else {}

    def networks(self) -> list[str]:
        return [str(one) for one in self._wanted().get("networks", [])]

    def keep(self, link: dict[str, Any]) -> None:
        self.own = link
        center.write_json(self._own_file, link)

    def _told(self) -> dict[str, Any]:
        path = extras.SHARED / "station.json"
        with contextlib.suppress(OSError):
            if abs(time.time() - path.stat().st_mtime) < FRESH_SECONDS:
                told = center.read_json(path, None)
                return told if isinstance(told, dict) else {}
        return {}

    def ready(self) -> bool:
        return self.on and self.own is not None

    def view(self) -> dict[str, Any]:
        told = self._told()
        state = told.get("state", "missing") if self.on else "off"
        return {
            "on": self.on,
            "state": "ready" if state == "on" and self.ready() else state,
            "problem": told.get("problem") if self.on else None,
            "rival": self.on and self.rival,
            "port": PORT,
            "standby": self.standby and self.standby.view(),
        }

    def turn_on(self, address: str) -> None:
        if not extras.SHARED.is_dir():
            raise center.Refused(400, "This part of the app is missing")
        with self._changing:
            networks = set(self._wanted().get("networks", []))
            if network := network_of(address):
                networks.add(network)
            wanted = {"on": True, "networks": sorted(networks)[-3:]}
            if wanted == self._wanted():
                return
            center.write_json(extras.SHARED / WANTED, wanted)
            link = self._laptop.link
            if link and link["address"] != HOST and link.get("kind") != "pc":
                self._former = link
                center.write_json(self._former_file, link)

    def turn_off(self) -> None:
        """The cameras stay saved here, for when it is turned on again."""
        with self._changing:
            center.write_json(extras.SHARED / WANTED, self._wanted() | {"on": False})
            former, self._former = self._former, None
            self.own = None
            self._own_file.unlink(missing_ok=True)
            self._former_file.unlink(missing_ok=True)
            self.rival = False
            if former:
                self._laptop.use(former, same=False)
            else:
                self._laptop.forget()

    # Requests to the camera program

    def _open(self, place: str, timeout: float) -> http.client.HTTPConnection:
        """Only a program that can read the shared folder knows the key."""
        key = self._told().get("key")
        if not self.on or not isinstance(key, str):
            raise center.NoAnswer("The camera program is still starting")
        link = http.client.HTTPConnection(HOST, DOOR, timeout=timeout)
        try:
            link.sock = socket.create_connection((HOST, DOOR), CONNECT_SECONDS)
            link.sock.sendall(f"{key} {place}\n".encode())
            link.sock.settimeout(timeout)
        except OSError as error:
            link.close()
            raise center.NoAnswer("The camera program doesn't answer") from error
        return link

    @contextlib.contextmanager
    def ask(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        place: str = "control",
        timeout: float = 45,
    ) -> Iterator[http.client.HTTPResponse]:
        link = self._open(place, timeout)
        try:
            link.request(
                method,
                path,
                body,
                {"Host": CONTROL_HOST, "Connection": "close"} | (headers or {}),
            )
            answer = link.getresponse()
        except (OSError, http.client.HTTPException) as error:
            link.close()
            raise center.NoAnswer("The camera program doesn't answer") from error
        try:
            yield answer
        finally:
            answer.close()  # lets the camera sleep again
            link.close()

    def get(self, path: str) -> Any:
        with self.ask("GET", path) as answer:
            data = json.loads(answer.read(center.MAX_ANSWER))
            if answer.status != 200:
                raise center.Refused(400, str(data.get("error", "That didn't work")))
            return data

    def change(self, path: str, body: dict[str, Any]) -> None:
        kind = {"Content-Type": "application/json"}
        with self.ask("POST", path, json.dumps(body).encode(), kind) as answer:
            data = json.loads(answer.read(center.MAX_ANSWER))
            if answer.status != 200:
                raise center.Refused(400, str(data.get("error", "That didn't work")))

    # Staying connected

    def run(self) -> None:
        looked_at = -float(RIVAL_SECONDS)
        while True:
            time.sleep(LOOK_SECONDS)
            try:
                if self.on and not self.ready() and self._told().get("key"):
                    self.connect()
                if self.on and time.monotonic() - looked_at >= RIVAL_SECONDS:
                    looked_at = time.monotonic()
                    self.look_for_rival()
            except (
                OSError,
                ValueError,
                KeyError,
                center.NoAnswer,
                center.Refused,
            ) as error:
                print(f"Not connected to the camera program yet: {error}")

    def connect(self) -> None:
        """The way a phone connects, with a code that nobody has to type."""
        self.change("/api/phones/code", {})
        link = center.pair(HOST, self.get("/api/phones")["code"])
        self.keep(link)
        if self.standby and self.standby.paired:
            return  # That one decides when the page shows it.
        self._laptop.use(link, same=False)
        print("This TrueNAS runs the cameras now")

    def look_for_rival(self) -> None:
        """A laptop that still connects to cameras itself would push this one out."""
        if not self._former:
            return
        try:
            link, answer = self._laptop._ask(self._former, "/v1/home", 25)
        except center.NoAnswer:
            self.rival = False
            return
        with contextlib.closing(link), contextlib.closing(answer):
            data = center.read_answer(answer) if answer.status == 200 else {}
        cameras = data.get("cameras") or []
        # A laptop that handed its cameras over says so.
        found = not data.get("station") and any(one.get("live") for one in cameras)
        if found and not self.rival:
            self._laptop.say(
                "The laptop also connects to its cameras",
                "Two connections to one camera keep ending each other. On the laptop, "
                "open System > TrueNAS and let this TrueNAS run the cameras.",
            )
        self.rival = found


class Dashboard(center.Handler):
    """The control center of the camera program, for browsers that are signed in."""

    server: "DashboardServer"

    def _get(self) -> None:
        if not self._known():
            if self.path == "/":
                host = self.headers.get("Host", "").rpartition(":")[0]
                if re.fullmatch(r"[\w.-]+", host):
                    place = {"Location": f"https://{host}:{center.PORT}/"}
                    self._send(303, b"", "text/plain", place)
                    return
            raise center.Refused(401, "Sign in first")
        self._pass("GET", None)

    def _post(self) -> None:
        length = self.headers.get("Content-Length", "")
        # Anything else, such as -1, would be read until the memory is full.
        if not re.fullmatch(r"\d{1,5}", length) or int(length) > MAX_REQUEST:
            self.close_connection = True
            raise center.Refused(400, "That is not readable")
        body = self.rfile.read(int(length))
        origin = self.headers.get("Origin")
        if origin and origin != f"https://{self.headers.get('Host')}":
            raise center.Refused(403, "That came from another website")
        if self.headers.get("Content-Type") != "application/json":
            raise center.Refused(400, "That is not readable")
        if not self._known():
            raise center.Refused(401, "Sign in first")
        standby = self.server.station.standby
        if standby and standby.paired and self.path in PC_ONLY:
            raise center.Refused(
                400, "Do that on the Windows PC. This TrueNAS then does the same"
            )
        if self.path == "/api/cameras/add" and self.server.station.rival:
            raise center.Refused(
                400,
                "The laptop still runs its cameras. On the laptop, open System > "
                "TrueNAS and let this TrueNAS run them",
            )
        self._pass("POST", body)

    def _pass(self, method: str, body: bytes | None) -> None:
        wanted = {
            name: self.headers[name]
            for name in ("Content-Type", "Range")
            if self.headers.get(name)
        }
        with self.server.station.ask(
            method, self.path, body, wanted, timeout=100
        ) as answer:
            more = {
                name: value
                for name in PASSED_ON
                if (value := answer.getheader(name)) is not None
            }
            more["Content-Security-Policy"] = POLICY
            if "Content-Length" not in more:
                more["Connection"] = "close"
                self.close_connection = True
            kind = more.pop("Content-Type", "application/octet-stream")
            self._begin(answer.status, kind, more)
            checked = time.monotonic()
            while chunk := answer.read1(center.CHUNK):
                self.wfile.write(chunk)
                if time.monotonic() - checked > 2:
                    checked = time.monotonic()
                    if not self.server.door.knows(self._token()):
                        self.close_connection = True
                        return


class DashboardServer(center.Server):
    def __init__(self, address: tuple[str, int], page: "center.Center") -> None:
        self.door = page.door
        self.station = page.station
        super().__init__(address, Dashboard, page.encryption)
