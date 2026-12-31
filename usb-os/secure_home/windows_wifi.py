"""Uses the PC's Wi-Fi for the first setup of a camera, through the Windows app.

This system is inside Windows and has no Wi-Fi. The app asks here what to do with the
PC's, holds each request until there is something, and says how it went. While the PC is
on the camera's own Wi-Fi, the app also keeps a few connections open. Whatever is sent to
HOST goes through one of them to the camera.

The PC may need the same adapter for its own network, so it is only away while a camera is
asked something. The app brings it back by itself if this program does not.
"""

import contextlib
import logging
import queue
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

from .windows_speaker import START_SECONDS, WAIT_SECONDS

logger = logging.getLogger(__name__)

# The camera, for the programs in here. Cameras answer on 443.
HOST = "127.0.0.2"
CAMERA = (HOST, 443)
# Where the app's connections come in, through the door in windows_link.py
WAITING = ("127.0.0.1", 18791)
SCANS = 3
# Longer than the app itself tries: about 5 s for each search, and three tries of 15 s
# to join and as long for an address
SCAN_SECONDS = 60
JOIN_SECONDS = 150
LEAVE_SECONDS = 180
SPARE_SECONDS = 10
CHUNK = 64 * 1024

NO_APP = "The Windows app did not answer. Quit it, open it again and try once more"


class WifiError(ValueError):
    """The PC's Wi-Fi did not do it, with a reason to show."""


class Orders:
    """One order at a time for the Windows app, and its answer."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._id = 0
        self._order: dict[str, Any] | None = None
        self._heard = False
        self._answer: dict[str, Any] | None = None

    def give(self, do: str, seconds: float, **more: Any) -> dict[str, Any]:
        with self._changed:
            # Numbers go on rising after a restart, so the app notices a new order.
            self._id = max(int(time.time() * 1000), self._id + 1)
            self._order = {"do": do, **more}
            self._heard, self._answer = False, None
            self._changed.notify_all()
            if self._changed.wait_for(lambda: self._heard, START_SECONDS):
                self._changed.wait_for(lambda: self._answer is not None, seconds)
            answer, self._order = self._answer, None  # must not start later
        if answer is None:
            raise WifiError(NO_APP)
        if answer.get("problem"):
            raise WifiError(str(answer["problem"]))
        return answer.get("result") or {}

    # Used by the Windows app

    def next(self, after: int) -> dict[str, Any]:
        with self._changed:
            self._changed.wait_for(
                lambda: self._id != after and self._order, WAIT_SECONDS
            )
            if self._id != after and self._order:
                self._heard = True
                self._changed.notify_all()
                return {"id": self._id, "order": self._order}
            return {"id": after, "order": None}

    def done(self, body: dict[str, Any]) -> None:
        with self._changed:
            if body.get("id") == self._id:
                self._answer = body
                self._changed.notify_all()


orders = Orders()


class Passage:
    """Joins what is sent to HOST with the connections that the app keeps ready."""

    def __init__(
        self,
        camera: tuple[str, int] = CAMERA,
        waiting: tuple[str, int] = WAITING,
    ) -> None:
        self._ready: queue.Queue[socket.socket] = queue.Queue()
        self._inside = socket.create_server(camera)
        try:
            self._app = socket.create_server(waiting)
        except OSError:
            self._inside.close()
            raise
        self._threads = [
            threading.Thread(target=work, daemon=True)
            for work in (self._keep, self._serve)
        ]
        for thread in self._threads:
            thread.start()

    def _keep(self) -> None:
        with contextlib.suppress(OSError):  # closed
            while True:
                self._ready.put(self._app.accept()[0])

    def _serve(self) -> None:
        with contextlib.suppress(OSError):  # closed
            while True:
                client = self._inside.accept()[0]
                threading.Thread(target=self._join, args=(client,), daemon=True).start()

    def _join(self, client: socket.socket) -> None:
        with client:
            try:
                there = self._ready.get(timeout=SPARE_SECONDS)
            except queue.Empty:
                logger.warning("The app has no connection to the camera")
                return
            with there:
                back = threading.Thread(target=_pass, args=(there, client), daemon=True)
                back.start()
                _pass(client, there)
                back.join()

    def close(self) -> None:
        for server in (self._inside, self._app):
            # Closing alone does not wake a thread that waits in accept.
            with contextlib.suppress(OSError):
                server.shutdown(socket.SHUT_RDWR)
            server.close()
        # Until they notice, the addresses are not free for the next camera.
        for thread in self._threads:
            thread.join()
        while not self._ready.empty():
            self._ready.get().close()


def _pass(source: socket.socket, target: socket.socket) -> None:
    with contextlib.suppress(OSError):
        while data := source.recv(CHUNK):
            target.sendall(data)
    # The other direction may still wait for something that can't come any more.
    for one in (source, target):
        with contextlib.suppress(OSError):
            one.shutdown(socket.SHUT_RDWR)


# What first_setup.py needs

# The Wi-Fi the PC itself uses, so that nobody has to type its name
_own: dict[str, str | None] = {"name": None}


def own_network() -> str | None:
    return _own["name"]


def scan(name: str | None = None) -> list[dict[str, Any]]:
    """The 2.4 GHz networks in range, also a hidden one if it is asked for by name."""
    found = orders.give("scan", SCAN_SECONDS, name=name, times=SCANS)
    _own["name"] = found.get("own") or _own["name"]
    return found["networks"]


def find_transmitter(name: str) -> str | None:
    named = [one for one in scan(name) if one["name"] == name]
    return max(named, key=lambda one: one["signal"])["bssid"] if named else None


@contextlib.contextmanager
def joined(name: str, bssid: str) -> Iterator[str]:
    """On the camera's own network. Gives the address that leads to the camera."""
    try:
        passage = Passage()
    except OSError as error:
        logger.warning("The way to the camera: %s", error)
        raise WifiError("Another setup is still going on. Try again soon") from None
    try:
        try:
            orders.give("join", JOIN_SECONDS, name=name, bssid=bssid)
            yield HOST
        finally:
            give_back()
    finally:
        passage.close()


def give_back() -> None:
    """The PC's own network again. The camera is looked for there afterwards."""
    try:
        orders.give("leave", LEAVE_SECONDS)
    except WifiError as error:
        logger.warning("The PC's own Wi-Fi: %s", error)
