"""A second command center on the NAS: alerts and cameras in any browser at home.

It connects to the laptop the way the phone app does: over the encrypted port 8790,
with a code from the laptop's System page. It never connects to a camera itself, so it
makes no difference which Wi-Fi a camera uses. It only makes connections to the
laptop, never the other way round, and the laptop needs no other open port.

Phones with the Secure Home app connect to phone_service.py, on another port. What the
other containers add to the page is in extras.py.

make_app.py packs this file and the web folder into the app's text, so that nothing
has to be copied to the NAS. It uses only what comes with Python, and openssl.
"""

import contextlib
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PORT = 8792
STATE = Path("/state")
WEB = Path(__file__).parent / "web"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/logo.svg": ("logo.svg", "image/svg+xml"),
}
KINDS = {".mp4": "video/mp4", ".zip": "application/zip"}
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; "
    "style-src 'self'; img-src 'self'; media-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

# The laptop has to use the same numbers. See usb-os/secure_home/phones.py.
LAPTOP_PORT = 8790
ROUNDS = 100_000
NAME = "TrueNAS command center"
# The laptop's firewall only answers these
HOME_NETWORKS = [
    ipaddress.ip_network(each)
    for each in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
]
# What may be asked from the laptop for a browser
MEDIA = re.compile(
    r"/(?:clips/[a-z][a-z0-9_]*/[\d+-]+\.(?:mp4|jpg|large\.jpg)"
    r"|live/[a-z][a-z0-9_]*\.mp4"
    r"|frigate/api/[A-Za-z0-9_-]+/latest\.jpg(?:\?[\w=&]*)?"
    r"|frigate/api/events/\w[\w.-]*/(?:clip\.mp4|snapshot\.jpg|thumbnail\.jpg))"
)

CONNECT_SECONDS = 5
# The laptop says every 60 seconds that it is still there.
STREAM_SECONDS = 90
GONE_SECONDS = 180
RETRY_SECONDS = (2, 5, 10, 30)
HOME_SECONDS = 10
MAX_ANSWER = 4 * 1024 * 1024
MAX_AT_ONCE = 6
KEEP_ALERTS = 200

CACHE_BYTES = 1000**3
# Longer clips are passed on as they come.
CACHE_ONE_BYTES = 64 * 1000**2

MAX_CONNECTIONS = 64
# Places are kept free for signed-in browsers. One browser uses up to 6.
MAX_FROM_ONE = 24
MAX_STRANGERS = 24
GREETING_SECONDS = 10
MAX_BODY = 4096
CHUNK = 64 * 1024
PING_SECONDS = 15

MIN_PASSWORD = 10
MAX_WRONG = 5
WRONG_SECONDS = 600
SESSION_SECONDS = 30 * 86400
MAX_SESSIONS = 50
COOKIE = "__Host-secure-home"


class Refused(Exception):
    """A request that is not carried out, with the reason."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


class NoAnswer(Exception):
    """The laptop can't be reached, or something else is at its address."""


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return default


def write_json(path: Path, data: Any) -> None:
    """Replace the file in one step, so that a power cut never leaves half of it."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    temporary.chmod(0o600)
    temporary.replace(path)


# The connection to the laptop


def proof(key: bytes, side: str, nonce: str, fingerprint: str) -> str:
    """Shows that a side knows the code, and which certificate it sees."""
    text = f"{side}|{nonce}|{fingerprint}"
    return hmac.new(key, text.encode(), "sha256").hexdigest()


def laptop_address(text: Any) -> str:
    try:
        address = ipaddress.IPv4Address(str(text).strip())
    except ValueError:
        address = None
    if not address or not any(address in network for network in HOME_NETWORKS):
        raise Refused(
            400, "Enter the laptop's address in numbers, such as 192.168.1.50"
        )
    return str(address)


def name_of(link: dict[str, Any]) -> str:
    """What a connection leads to, in the words of the page."""
    if link.get("kind") == "pc":
        return "Windows PC"
    return "camera program" if link["address"] == cameras.HOST else "laptop"


def connect(
    address: str, fingerprint: str | None, timeout: float
) -> tuple[http.client.HTTPSConnection, str]:
    """Reach the laptop. Nothing is sent to one with another certificate."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    # The laptop makes its own certificate. This exact one is compared below.
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    link = http.client.HTTPSConnection(
        address, LAPTOP_PORT, timeout=CONNECT_SECONDS, context=context
    )
    try:
        link.connect()
        seen = hashlib.sha256(link.sock.getpeercert(True)).hexdigest()
        if fingerprint and not hmac.compare_digest(seen, fingerprint):
            raise NoAnswer("Another computer answers at the laptop's address")
        link.sock.settimeout(timeout)
    except OSError as error:
        link.close()
        who = name_of({"address": address})
        raise NoAnswer(f"The {who} doesn't answer") from error
    except NoAnswer:
        link.close()
        raise
    return link, seen


def read_answer(answer: http.client.HTTPResponse) -> dict[str, Any]:
    raw = answer.read(MAX_ANSWER + 1)
    try:
        data = json.loads(raw) if len(raw) <= MAX_ANSWER else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise NoAnswer("The laptop sent something unreadable")
    return data


def pair(address: str, code: str, fingerprint: str | None = None) -> dict[str, Any]:
    """Connect with the code from the System page. Neither side sends the code."""
    link, seen = connect(address, fingerprint, 20)
    nonce = secrets.token_hex(16)
    plain = "".join(filter(str.isalnum, code)).upper()
    key = hashlib.pbkdf2_hmac("sha256", plain.encode(), nonce.encode(), ROUNDS)
    question = {
        "name": NAME,
        "nonce": nonce,
        "proof": proof(key, "phone", nonce, seen),
    }
    try:
        link.request("POST", "/v1/pair", json.dumps(question))
        answer = link.getresponse()
        data = read_answer(answer)
    except (OSError, http.client.HTTPException) as error:
        raise NoAnswer("The laptop doesn't answer") from error
    finally:
        link.close()
    if answer.status != 200:
        raise Refused(403, str(data.get("error", "The laptop refused"))[:200])
    given = str(data.get("proof")).encode()
    if not hmac.compare_digest(proof(key, "laptop", nonce, seen).encode(), given):
        raise Refused(403, "Something at that address is not the laptop")
    return {"address": address, "fingerprint": seen, "token": str(data["token"])}


def local_path(path: Any) -> str | None:
    """The address on this page of something the laptop has, or None if not allowed."""
    path = str(path or "").removeprefix("/v1")
    return f"/laptop{path}" if MEDIA.fullmatch(path) else None


class Laptop:
    """What the laptop knows, kept up to date for every open page."""

    def __init__(self, folder: Path) -> None:
        self._saved = folder / "laptop.json"
        self._saved_alerts = folder / "alerts.json"
        self.changed = threading.Condition()
        self.revision = 0
        self.link: dict[str, Any] | None = read_json(self._saved, None)
        self._alerts: list[dict[str, Any]] = read_json(self._saved_alerts, [])
        self._home: dict[str, Any] = {"cameras": [], "recordings": []}
        self.silent = False
        self.sounds: dict[str, Any] | None = None  # what the app can play
        self._connected = False
        self._problem: str | None = None
        self._viewers = 0
        self._look = threading.Event()
        # Both clocks: one for how long, and one to show
        self._heard = (time.monotonic(), time.time())
        self._gone = False
        self._at_once = threading.BoundedSemaphore(MAX_AT_ONCE)
        self.live_problem: str | None = None
        self._stream: ssl.SSLSocket | None = None

    def start(self) -> None:
        extras.tell_address(self.link and self.link["address"])
        for work in (self._listen, self._keep_looking, self._notice_silence):
            threading.Thread(target=work, daemon=True).start()

    def use(self, link: dict[str, Any], same: bool | None) -> None:
        """Start using a laptop that was just connected, or its new address.

        With None for same, it is one that was used before, and knows itself how far.
        """
        with self.changed:
            after = (self.link or {}).get("after", 0) if same else 0
            if same is None:
                after = link.get("after", 0)
            if not same:
                self._home = {"cameras": [], "recordings": []}
            self.link = link | {"after": after}
            write_json(self._saved, self.link)
            self._heard = (time.monotonic(), time.time())
            self._gone = self._connected = False
            self._problem = None
            if self._stream:
                # Ends the waiting for the old one. The plain socket's own shutdown,
                # because the encrypted one's isn't meant for another thread.
                with contextlib.suppress(OSError):
                    socket.socket.shutdown(self._stream, socket.SHUT_RDWR)
            self._change()
        extras.tell_address(link["address"])
        self._look.set()

    def forget(self) -> None:
        """No laptop, until another one is connected."""
        with self.changed:
            self.link = None
            self._saved.unlink(missing_ok=True)
            self._home = {"cameras": [], "recordings": []}
            self._gone = self._connected = False
            self._problem = None
            self._change()
        extras.tell_address(None)

    @property
    def who(self) -> str:
        return name_of(self.link) if self.link else "laptop"

    def say(self, title: str, text: str, **more: Any) -> None:
        """An alert of this page itself, or of a laptop that adds its sensors."""
        with self.changed:
            self._add(title, text, **more)

    def _change(self) -> None:
        self.revision += 1
        self.changed.notify_all()

    def view(self) -> dict[str, Any]:
        with self.changed:
            return {
                "time": time.time(),
                "address": self.link["address"] if self.link else None,
                "here": self.who == "camera program",
                "pc": self.who == "Windows PC",
                "connected": self._connected,
                "gone": self._gone,
                "heard": self._heard[1],
                "problem": self._problem,
                "silent": self.silent,
                "alerts": self._alerts[-50:][::-1],
                **self._home,
            }

    def wait(self, revision: int, seconds: float) -> int:
        """Until there is something newer to show, or the time is over."""
        with self.changed:
            self.changed.wait_for(lambda: self.revision != revision, seconds)
            return self.revision

    def alerts_after(self, number: int, seconds: float) -> list[dict[str, Any]]:
        """Newer alerts, waiting for one if there is none. Their numbers only go up."""

        def newer() -> list[dict[str, Any]]:
            return [alert for alert in self._alerts if alert["id"] > number]

        with self.changed:
            return self.changed.wait_for(newer, seconds) or []

    @contextlib.contextmanager
    def viewer(self) -> Iterator[None]:
        """The laptop is only asked for pictures while somebody looks."""
        with self.changed:
            self._viewers += 1
        self._look.set()
        try:
            yield
        finally:
            with self.changed:
                self._viewers -= 1

    def ask(
        self, path: str, timeout: float, body: dict[str, Any] | None = None
    ) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse]:
        """Send a request as the connected laptop's phone. The caller closes it."""
        used = self.link
        if used is None:
            raise NoAnswer("Nothing is connected yet")
        return self._ask(used, path, timeout, body=body)

    @staticmethod
    def _ask(
        used: dict[str, Any],
        path: str,
        timeout: float,
        ready: Callable[[ssl.SSLSocket], None] = lambda _: None,
        body: dict[str, Any] | None = None,
    ) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse]:
        link, _ = connect(used["address"], used["fingerprint"], timeout)
        try:
            ready(link.sock)
            link.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                {"Authorization": f"Bearer {used['token']}"},
            )
            return link, link.getresponse()
        except (OSError, http.client.HTTPException) as error:
            link.close()
            who = name_of(used)
            raise NoAnswer(f"The {who} doesn't answer") from error
        except NoAnswer:
            link.close()
            raise

    @contextlib.contextmanager
    def fetch(
        self, path: str, timeout: float = 45, body: dict[str, Any] | None = None
    ) -> Iterator[Any]:
        """The same, with a limit on how much is asked at once."""
        if not self._at_once.acquire(timeout=20):
            raise NoAnswer(f"The {self.who} is busy")
        try:
            link, answer = self.ask(path, timeout, body)
            try:
                yield answer
            finally:
                answer.close()  # lets the camera sleep again
                link.close()
        finally:
            self._at_once.release()

    # Alerts

    def _listen(self) -> None:
        tries = 0
        while True:
            used = self.link
            if used is None:
                with self.changed:
                    self.changed.wait_for(lambda: self.link is not None)
                continue
            heard = self._heard[0]
            try:
                self._follow(used)
                problem = "The laptop ended the connection"
            except NoAnswer as error:
                problem = str(error)
            except Refused:
                problem = "The laptop no longer accepts this TrueNAS. Connect it again"
            except (OSError, ValueError, http.client.HTTPException):
                problem = "The laptop doesn't answer"
            problem = problem.replace("laptop", name_of(used))
            with self.changed:
                if self.link is not used:
                    tries = 0
                    continue  # another one was connected meanwhile
                if self._connected or problem != self._problem:
                    print(problem)
                    self._connected, self._problem = False, problem
                    self._change()
                tries = 0 if self._heard[0] != heard else tries + 1
                pause = RETRY_SECONDS[min(tries, len(RETRY_SECONDS) - 1)]
                self.changed.wait_for(lambda: self.link is not used, pause)

    def _follow(self, used: dict[str, Any]) -> None:
        """Stay connected and take each alert the moment the laptop sends it."""

        def ready(stream: ssl.SSLSocket) -> None:
            with self.changed:
                self._stream = stream
                if self.link is not used:
                    raise NoAnswer("Another connection took over")

        path = f"/v1/alerts?after={used['after']}"
        link, answer = self._ask(used, path, STREAM_SECONDS, ready)
        try:
            if answer.status == 401:
                raise Refused(401, "")
            if answer.status != 200:
                raise NoAnswer("The laptop is still starting")
            while line := answer.readline(CHUNK):
                data = json.loads(line)
                with self.changed:
                    if self.link is not used:
                        return
                    self._hear(used, data)
        finally:
            self._stream = None
            answer.close()
            link.close()

    def _hear(self, used: dict[str, Any], data: dict[str, Any]) -> None:
        self._heard = (time.monotonic(), time.time())
        if self._gone:
            self._gone = False
            self._add(f"The {self.who} answers again", "", quiet=True)
        if not self._connected:
            print(f"Connected to the {self.who}")
            self._connected, self._problem = True, None
            self._look.set()
            self._change()
        if "silent" in data and self.silent != bool(data["silent"]):
            self.silent = bool(data["silent"])
            self._change()
        if isinstance(alert := data.get("alert"), dict):
            used["after"] = int(alert["id"])
            write_json(self._saved, used)
            # The laptop's clock may be wrong when there is no internet.
            self._add(
                str(alert["title"]),
                str(alert["text"]),
                urgent=bool(alert.get("urgent")),
                quiet=bool(alert.get("quiet")),
                camera=alert.get("camera"),
                moment=time.time() - max(float(data.get("age", 0)), 0),
            )
            self._look.set()

    def _add(
        self,
        title: str,
        text: str,
        urgent: bool = False,
        quiet: bool = False,
        camera: str | None = None,
        moment: float | None = None,
    ) -> None:
        self._alerts.append(
            {
                "id": self._alerts[-1]["id"] + 1 if self._alerts else 1,
                "title": title[:200],
                "text": text[:1000],
                "urgent": urgent,
                "quiet": quiet,
                "camera": str(camera)[:64] if camera else None,
                "time": moment or time.time(),
            }
        )
        del self._alerts[:-KEEP_ALERTS]
        write_json(self._saved_alerts, self._alerts)
        self._change()

    def _notice_silence(self) -> None:
        while True:
            time.sleep(1)
            self.check_gone()

    def check_gone(self) -> None:
        """A laptop that was stolen or lost its power can't send an alert itself."""
        with self.changed:
            quiet_for = time.monotonic() - self._heard[0]
            if self.link is None or self._gone or quiet_for < GONE_SECONDS:
                return
            self._gone = True
            reason = (
                "It may have lost its power or its Wi-Fi, or somebody switched it off."
            )
            if self.who == "camera program":
                reason = "Restart the app on the TrueNAS."
            elif self.who == "Windows PC":
                # Without its questions, this TrueNAS would have taken over by now.
                reason = (
                    "It is on and runs the cameras, but lets nobody in. Allow Secure "
                    "Home in its firewall, for private networks."
                )
            self._add(
                f"The {self.who} stopped answering",
                f"{reason} Until it answers, no camera alerts arrive here.",
                urgent=True,
                quiet=self.silent,
            )

    # Cameras

    def _keep_looking(self) -> None:
        while True:
            self._look.wait(HOME_SECONDS)
            self._look.clear()
            if self._viewers and self.link:
                with contextlib.suppress(
                    NoAnswer, OSError, ValueError, http.client.HTTPException
                ):
                    self.look()

    def look(self) -> None:
        used = self.link
        with self.fetch("/v1/home", 25) as answer:
            if answer.status != 200:
                return
            data = read_answer(answer)
        shift = time.time() - float(data["time"])
        shift = round(shift) if abs(shift) > 30 else 0
        home = {
            "cameras": [
                {
                    "name": str(camera["name"]),
                    "time": camera["time"] and camera["time"] + shift,
                    "picture": local_path(camera["picture"]),
                    "large": local_path(camera["large"]),
                    "current": bool(camera.get("current")),
                    "live": local_path(camera["live"]),
                    "battery": camera.get("battery"),
                }
                for camera in data["cameras"]
            ],
            "recordings": [
                {
                    "camera": str(item["camera"]),
                    "time": item["time"] + shift,
                    "what": str(item["what"]),
                    "picture": local_path(item["picture"]),
                    "clip": local_path(item["clip"]),
                }
                for item in data["recordings"]
            ],
        }
        sounds = data.get("sounds")
        with self.changed:
            if self.link is used:
                self.sounds = sounds if isinstance(sounds, dict) else None
            if self.link is used and home != self._home:
                self._home = home
                self._change()


class Cache:
    """Clips that somebody opened, so that the laptop sends each one only once.

    A browser asks for a video in parts, which the laptop doesn't offer.
    """

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        folder.mkdir(exist_ok=True)
        for path in folder.glob("*.part"):
            path.unlink()
        self._locks = [threading.Lock() for _ in range(16)]
        self._cleaning = threading.Lock()

    def get(self, laptop: Laptop, path: str) -> Path | None:
        """The file, or None if it is too large to keep."""
        # The certificate too, because another laptop can have a clip of that name
        name = digest(f"{laptop.link and laptop.link['fingerprint']} {path}")
        place = self._folder / name
        with self._locks[int(name[0], 16)]:
            if place.exists():
                place.touch()
                return place
            with laptop.fetch(f"/v1{path}") as answer:
                if answer.status != 200:
                    raise Refused(404, f"The {laptop.who} no longer has that recording")
                size = int(answer.getheader("Content-Length") or CACHE_ONE_BYTES + 1)
                if size > CACHE_ONE_BYTES:
                    return None
                part = place.with_suffix(".part")
                with part.open("wb") as file:
                    while chunk := answer.read(CHUNK):
                        file.write(chunk)
                if part.stat().st_size != size:
                    part.unlink()
                    raise NoAnswer(f"The {laptop.who} doesn't answer")
                part.replace(place)
        self._clean_up()
        return place

    def _clean_up(self) -> None:
        with self._cleaning:
            found = []
            for path in self._folder.iterdir():
                if not path.suffix:
                    details = path.stat()
                    found.append((details.st_mtime, details.st_size, path))
            used = sum(size for _, size, _ in found)
            for _, size, path in sorted(found):
                if used <= CACHE_BYTES:
                    break
                path.unlink()
                used -= size


# Who may look


def scramble(password: str, salt: str) -> str:
    return hashlib.scrypt(
        password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1
    ).hex()


class Door:
    """The password, and the browsers that are signed in with it."""

    def __init__(self, folder: Path) -> None:
        self._saved = folder / "password.json"
        self._saved_sessions = folder / "sessions.json"
        self._lock = threading.Lock()
        self._password: dict[str, str] | None = read_json(self._saved, None)
        self._sessions: dict[str, float] = read_json(self._saved_sessions, {})
        self._wrong: dict[str, list[float]] = {}

    @property
    def is_set(self) -> bool:
        return self._password is not None

    @staticmethod
    def check_new(password: Any) -> str:
        if not isinstance(password, str) or len(password) < MIN_PASSWORD:
            raise Refused(400, f"The password needs at least {MIN_PASSWORD} characters")
        if len(password) > 200:
            raise Refused(400, "The password is too long")
        return password

    def set(self, password: str) -> None:
        """Every browser has to sign in again."""
        salt = secrets.token_hex(16)
        with self._lock:
            self._password = {"salt": salt, "hash": scramble(password, salt)}
            write_json(self._saved, self._password)
            self._sessions = {}
            write_json(self._saved_sessions, self._sessions)

    def count(self, address: str) -> None:
        """Take one of the few tries that each address has."""
        now = time.monotonic()
        with self._lock:
            self._wrong = {
                one: recent
                for one, times in self._wrong.items()
                if (recent := [each for each in times if now - each < WRONG_SECONDS])
            }
            tried = self._wrong.setdefault(address, [])
            if len(tried) >= MAX_WRONG:
                raise Refused(429, "Too many tries. Wait 10 minutes")
            tried.append(now)

    def check(self, password: Any, address: str) -> None:
        self.count(address)
        with self._lock:  # one at a time, because each takes memory
            saved = self._password
            given = scramble(str(password)[:200], saved["salt"]) if saved else ""
            if not saved or not hmac.compare_digest(saved["hash"], given):
                raise Refused(403, "That password is not right")
        self.forgive(address)

    def welcome(self) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessions[digest(token)] = time.time()
            newest = sorted(self._sessions.items(), key=lambda item: item[1])
            self._sessions = dict(newest[-MAX_SESSIONS:])
            write_json(self._saved_sessions, self._sessions)
        return token

    def forgive(self, address: str) -> None:
        with self._lock:
            self._wrong.pop(address, None)

    def knows(self, token: str) -> bool:
        key, now = digest(token), time.time()
        with self._lock:
            used = self._sessions.get(key)
            if used is None or now - used > SESSION_SECONDS:
                return False
            if now - used > 86400:
                self._sessions[key] = now
                write_json(self._saved_sessions, self._sessions)
            return True

    def goodbye(self, token: str) -> None:
        with self._lock:
            if self._sessions.pop(digest(token), None):
                write_json(self._saved_sessions, self._sessions)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    server: "Center"

    def setup(self) -> None:
        # Here, and not while accepting, so a slow caller only holds up itself.
        self.request.settimeout(GREETING_SECONDS)
        self.request = self.server.encryption.wrap_socket(
            self.request, server_side=True
        )
        self.request.settimeout(self.timeout)
        super().setup()

    def finish(self) -> None:
        try:
            super().finish()
        finally:
            self.request.close()

    def _token(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return value
        return ""

    def _known(self) -> bool:
        known = self.server.door.knows(self._token())
        if known:
            self.server.places.welcome(self.client_address[0])
        return known

    def _run(self, work: Callable[[], None]) -> None:
        """Carry out a request. A problem before the answer began becomes the answer."""
        self._began = False
        try:
            work()
        except (Refused, NoAnswer) as error:
            status = error.status if isinstance(error, Refused) else 503
            self._fail(status, str(error))
        except http.client.HTTPException:
            self._fail(503, "No answer. Try again in a minute")

    def _fail(self, status: int, reason: str) -> None:
        if self._began:
            self.close_connection = True
        else:
            self._send_json(status, {"error": reason})

    def do_GET(self) -> None:
        self._run(self._get)

    def _get(self) -> None:
        if page := PAGES.get(self.path):
            self._send(200, self.server.pages[page[0]], page[1])
        elif self.path == "/api/start":
            known = self._known()
            self._send_json(
                200,
                {
                    "set_up": self.server.door.is_set,
                    "signed_in": known,
                    "here": self.server.station.on,
                },
            )
        elif not self._known():
            raise Refused(401, "Sign in first")
        elif self.path == "/api/events":
            self._send_events()
        elif self.path == "/api/phones":
            self._send_json(200, self.server.phones.view())
        elif self.path == "/api/live-problem":
            self._send_json(200, {"problem": self.server.laptop.live_problem})
        elif self.path == "/api/extras":
            view = extras.view() | {"station": self.server.station.view()}
            self._send_json(200, view)
        elif self.path == "/api/copies":
            self._send_json(200, extras.days())
        elif self.path.startswith("/api/copies/"):
            day = self.path.removeprefix("/api/copies/")
            self._send_json(200, extras.saved(day))
        elif self.path.startswith("/copies/"):
            self._send_file(extras.saved_file(self.path))
        else:
            self._send_media(self.path.removeprefix("/laptop"))

    def _send_media(self, path: str) -> None:
        if path == self.path or not MEDIA.fullmatch(path):
            raise Refused(404, "Not found")
        if path.startswith("/clips/"):
            self._send_clip(path)
        elif path.startswith("/live/"):
            self._send_live(path)
        else:
            self._pass_on(path)

    def do_POST(self) -> None:
        self._run(self._post)

    def _read_body(self) -> dict[str, Any]:
        length = self.headers.get("Content-Length", "")
        # Anything else, such as -1, would be read until the memory is full.
        if not re.fullmatch(r"\d{1,4}", length) or int(length) > MAX_BODY:
            self.close_connection = True
            raise Refused(400, "That is not readable")
        try:
            body = json.loads(self.rfile.read(int(length)))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "That is not readable")
        return body

    def _post(self) -> None:
        body = self._read_body()
        # So that no other website can send something from a signed-in browser
        origin = self.headers.get("Origin")
        if origin and origin != f"https://{self.headers.get('Host')}":
            raise Refused(403, "That came from another website")
        if self.headers.get("Content-Type") != "application/json":
            raise Refused(400, "That is not readable")
        if self.path == "/api/setup":
            self._set_up(body)
        elif self.path == "/api/sign-in":
            self.server.door.check(body.get("password"), self.client_address[0])
            self._send_welcome()
        elif not self._known():
            raise Refused(401, "Sign in first")
        elif self.path == "/api/sign-out":
            self.server.door.goodbye(self._token())
            self._send_json(200, {})
        elif self.path == "/api/password":
            new = self.server.door.check_new(body.get("new"))
            self.server.door.check(body.get("current"), self.client_address[0])
            self.server.door.set(new)
            self._send_welcome()
        elif self.path == "/api/laptop":
            self._change_laptop(body)
        elif self.path == "/api/station":
            self._change_station(body)
        elif self.path == "/api/phones/code":
            self.server.phones.make_code()
            self._send_json(200, self.server.phones.view())
        elif self.path == "/api/phones/remove":
            self.server.phones.remove(body.get("id"))
            self._send_json(200, self.server.phones.view())
        else:
            raise Refused(404, "Not found")

    def _set_up(self, body: dict[str, Any]) -> None:
        """The first start, or a forgotten password.

        Only somebody at the laptop's screen can see its code. After the first time it
        has to be the same laptop, so nobody can take over this page with another one.
        """
        password = self.server.door.check_new(body.get("password"))
        if body.get("here"):
            self._set_up_here(password, str(body.get("code", "")))
            return
        address, code = laptop_address(body.get("address")), str(body.get("code", ""))
        self.server.door.count(self.client_address[0])
        with self.server.pairing:
            used = self.server.laptop.link
            if self.server.door.is_set and not used:
                raise Refused(403, "Sign in first")
            link = pair(address, code, used and used["fingerprint"])
            self.server.laptop.use(link, same=bool(used))
            self.server.door.set(password)
        self.server.door.forgive(self.client_address[0])
        print("The password was set, with a code from the laptop")
        self._send_welcome()

    def _set_up_here(self, password: str, code: str) -> None:
        """Without the laptop. Only the owner of the TrueNAS can read the app's log."""
        self.server.door.count(self.client_address[0])
        plain = "".join(filter(str.isalnum, code)).upper()
        if not hmac.compare_digest(plain.encode(), self.server.log_code.encode()):
            raise Refused(403, "That code is not right")
        if not self.server.door.is_set:
            self.server.station.turn_on(self._own_host())
        self.server.door.set(password)
        self.server.door.forgive(self.client_address[0])
        self.server.new_log_code()
        self._send_welcome()

    def _own_host(self) -> str:
        """The address that the browser used, which is on the cameras' network."""
        return self.headers.get("Host", "").rpartition(":")[0]

    def _change_station(self, body: dict[str, Any]) -> None:
        with self.server.pairing:
            if body.get("on") is True:
                self.server.station.turn_on(self._own_host())
            elif body.get("on") is False:
                self.server.station.turn_off()
        self._send_json(200, self.server.station.view())

    def _change_laptop(self, body: dict[str, Any]) -> None:
        """Its new address, or with a code, a new connection."""
        if self.server.station.on:
            raise Refused(400, "This TrueNAS runs the cameras. Turn that off first")
        address, code = laptop_address(body.get("address")), str(body.get("code", ""))
        laptop = self.server.laptop
        with self.server.pairing:
            used = laptop.link
            if code.strip():
                link = pair(address, code)
            elif used:
                connect(address, used["fingerprint"], CONNECT_SECONDS)[0].close()
                link = used | {"address": address}
            else:
                raise Refused(400, "Enter the code from the laptop")
            same = bool(used) and used["fingerprint"] == link["fingerprint"]
            laptop.use(link, same)
        self._send_json(200, {})

    def _send_welcome(self) -> None:
        cookie = f"{COOKIE}={self.server.door.welcome()}; Path=/; Secure; HttpOnly; "
        cookie += "SameSite=Strict; Max-Age=31536000"
        self._send(200, b"{}", "application/json", {"Set-Cookie": cookie})

    def _send_events(self) -> None:
        """Stay connected and send everything again whenever something changed."""
        self._begin(200, "text/event-stream", {"Connection": "close"})
        laptop, revision, sent = self.server.laptop, -1, None
        with laptop.viewer():
            while self._known():
                newest = laptop.wait(revision, PING_SECONDS)
                if newest != revision or sent is None:
                    revision, sent = newest, True
                    data = json.dumps(laptop.view())
                    self.wfile.write(f"data: {data}\n\n".encode())
                else:
                    self.wfile.write(b"event: ping\ndata:\n\n")

    def _send_clip(self, path: str) -> None:
        saved = self.server.cache.get(self.server.laptop, path)
        if saved is None:
            self._pass_on(path)
            return
        self._send_file(saved, "video/mp4" if path.endswith(".mp4") else "image/jpeg")

    def _send_file(self, path: Path, kind: str = "") -> None:
        """Send a file, or the part of it that a video player asks for."""
        kind = kind or KINDS[path.suffix]
        with path.open("rb") as file:
            size = os.fstat(file.fileno()).st_size
            first, last = 0, size - 1
            wanted = re.fullmatch(
                r"bytes=(\d{0,15})-(\d{0,15})", self.headers.get("Range", "")
            )
            if wanted and wanted[1]:
                first = int(wanted[1])
                last = min(int(wanted[2] or last), last)
            elif wanted and wanted[2]:
                first = max(size - int(wanted[2]), 0)
            else:
                wanted = None
            if wanted and first > last:
                self._send(416, b"", kind, {"Content-Range": f"bytes */{size}"})
                return
            left = last - first + 1
            # The name has the time in it, so what it shows never changes.
            more = {
                "Accept-Ranges": "bytes",
                "Content-Length": str(left),
                "Cache-Control": "private, max-age=86400",
            }
            if wanted:
                more["Content-Range"] = f"bytes {first}-{last}/{size}"
            self._begin(206 if wanted else 200, kind, more)
            file.seek(first)
            while left and (chunk := file.read(min(CHUNK, left))):
                self.wfile.write(chunk)
                left -= len(chunk)

    def _send_live(self, path: str) -> None:
        laptop = self.server.laptop
        laptop.live_problem = None
        try:
            self._pass_on(path)
        except (Refused, NoAnswer) as error:
            # A video player can't show this itself, so the page asks for it.
            laptop.live_problem = str(error)
            raise

    def _pass_on(self, path: str) -> None:
        with self.server.laptop.fetch(f"/v1{path}") as answer:
            if answer.status != 200:
                with contextlib.suppress(NoAnswer):
                    reason = str(read_answer(answer).get("error", ""))[:200]
                    raise Refused(503, reason or "There is no picture yet")
                raise Refused(503, "There is no picture yet")
            kind = "video/mp4" if path.endswith(".mp4") else "image/jpeg"
            length = answer.getheader("Content-Length")
            self._begin(
                200,
                kind,
                {"Content-Length": length} if length else {"Connection": "close"},
            )
            checked = time.monotonic()
            while chunk := answer.read1(CHUNK):
                self.wfile.write(chunk)
                if time.monotonic() - checked > 2:
                    checked = time.monotonic()
                    if not self.server.door.knows(self._token()):
                        self.close_connection = True
                        return

    def _begin(self, status: int, kind: str, more: dict[str, str]) -> None:
        self._began = True
        self.send_response(status)
        for name, value in ({"Content-Type": kind} | HEADERS | more).items():
            self.send_header(name, value)
        self.end_headers()

    def _send(
        self, status: int, body: bytes, kind: str, more: dict[str, str] | None = None
    ) -> None:
        if self.close_connection:
            more = (more or {}) | {"Connection": "close"}
        self._begin(status, kind, {"Content-Length": str(len(body))} | (more or {}))
        self.wfile.write(body)

    def _send_json(self, status: int, data: Any) -> None:
        self._send(status, json.dumps(data).encode(), "application/json")

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Places:
    """Who may open another connection, so that strangers can't take them all."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: Counter[str] = Counter()
        self._known: set[str] = set()

    def welcome(self, address: str) -> None:
        with self._lock:
            self._known.add(address)

    def take(self, address: str) -> bool:
        with self._lock:
            strangers = sum(
                count for one, count in self._open.items() if one not in self._known
            )
            if (
                self._open.total() >= MAX_CONNECTIONS
                or self._open[address] >= MAX_FROM_ONE
                or (address not in self._known and strangers >= MAX_STRANGERS)
            ):
                return False
            self._open[address] += 1
            return True

    def leave(self, address: str) -> None:
        with self._lock:
            self._open[address] -= 1
            self._open += Counter()  # forgets those with none


class Server(ThreadingHTTPServer):
    """Encrypted, and with a limit on who may open how many connections."""

    daemon_threads = True

    def __init__(
        self, address: tuple[str, int], handler: Any, encryption: ssl.SSLContext
    ) -> None:
        self.encryption = encryption
        self.places = Places()
        super().__init__(address, handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self.places.take(client_address[0]):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.places.leave(client_address[0])

    def handle_error(self, request: Any, client_address: Any) -> None:
        error = sys.exception()
        # A browser that closes a page ends its requests this way.
        if not isinstance(error, OSError):
            print(f"A request failed: {error!r}")


class Center(Server):
    def __init__(self, address: tuple[str, int], state: Path) -> None:
        certificate = make_certificate(state)
        encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        encryption.minimum_version = ssl.TLSVersion.TLSv1_2
        encryption.load_cert_chain(certificate, certificate.with_suffix(".key"))
        # Read through the loader, because the app runs from one packed file.
        self.pages = {
            name: __loader__.get_data(str(WEB / name)) for name, _ in PAGES.values()
        }
        self.door = Door(state)
        self.laptop = Laptop(state)
        self.station = cameras.Station(state, self.laptop)
        self.new_log_code()
        self.cache = Cache(state / "clips")
        self.pairing = threading.Lock()
        self.phones = phone_service.Phones(
            state, phone_service.fingerprint(certificate)
        )
        self.standby = standby.Standby(state, self.station, self.laptop, self.phones)
        self.station.standby = self.standby
        super().__init__(address, Handler, encryption)

    def new_log_code(self) -> None:
        letters = phone_service.LETTERS
        self.log_code = "".join(secrets.choice(letters) for _ in range(12))
        shown = "-".join(re.findall("....", self.log_code))
        print(f"Code to start, or for a forgotten password: {shown}")


def make_certificate(folder: Path) -> Path:
    """Made once, so that a browser that trusts it keeps trusting it."""
    certificate = folder / "center.pem"
    if not certificate.exists():
        key, new = certificate.with_suffix(".key"), certificate.with_suffix(".new")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-noenc", "-days", "7300"]
            + ["-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=Secure Home"]
            + ["-addext", "subjectAltName=DNS:secure-home-nas.local"]
            + ["-keyout", str(key), "-out", str(new)],
            check=True,
            capture_output=True,
        )
        key.chmod(0o600)
        new.replace(certificate)
    return certificate


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    os.umask(0o077)
    known.prepare()
    center = Center(("", PORT), STATE)
    center.laptop.start()
    phones = phone_service.PhoneServer(("", phone_service.PORT), center)
    dashboard = cameras.DashboardServer(("", cameras.PORT), center)
    for work in (
        phones.serve_forever,
        dashboard.serve_forever,
        center.station.run,
        center.standby.run,
    ):
        threading.Thread(target=work, daemon=True).start()
    print(f"Ready. Open https://<address of this TrueNAS>:{PORT} in a browser")
    center.serve_forever()


# At the end, because these parts build on this one
import cameras
import extras
import known
import phone_service
import standby
