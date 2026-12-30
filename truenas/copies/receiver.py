"""Keeps a second copy of the camera clips and incident reports on the NAS.

The computer that sends them can only add files. Nothing here reads one back, lists, changes or deletes
one on request, so whoever steals it can't get at the copies. Old clips are
deleted by age. They only make room for new ones after SAFE_DAYS, so nobody can push
out recent clips by sending many new ones.

make_app.py puts this whole file into the app's text, so that nothing has to be
copied to the NAS. It uses only what comes with Python, and openssl.
"""

import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import Counter
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PORT = 8791
CLIPS = Path("/clips")
STATE = Path("/state")

GB = 1000**3
SAFE_DAYS = 30
DAY = 86400
MAX_CLIP_BYTES = GB
MAX_CLIP_SECONDS = 6 * 3600
# An incident lasts as long as somebody stays
MAX_REPORT_SECONDS = 14 * DAY
CLEAN_UP_SECONDS = 3600
SHOW_SECONDS = 300
MAX_CONNECTIONS = 16
# So that one device that says nothing can't keep the sender out
MAX_FROM_ONE = 4
GREETING_SECONDS = 10
CHUNK = 256 * 1024

# The sender has to use the same numbers. See usb-os/secure_home/clip_copies.py.
ROUNDS = 100_000
CODE_LENGTH = 12
# No characters that are easy to mix up, because this gets typed over.
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
MAX_ATTEMPTS = 5

CAMERA = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
# With a space, so that no camera can have this name
REPORTS = "Incident reports"
SAVED = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_-]*/\d{4}-\d\d-\d\d/[^/]+\.mp4"
    rf"|{REPORTS}/\d{{4}}-\d\d-\d\d/[^/]+\.zip"
)


class Refused(Exception):
    """A request that is not carried out, with the reason."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status


@dataclass(frozen=True)
class Clip:
    camera: str
    start: int
    end: int
    # Seconds between the sender's time zone and UTC
    offset: int
    size: int
    sha256: str
    # What happened in an incident. Its name is in the camera's place.
    report: bool = False

    @classmethod
    def from_query(cls, query: str, report: bool = False) -> "Clip":
        fields = dict(urllib.parse.parse_qsl(query))
        longest = MAX_REPORT_SECONDS if report else MAX_CLIP_SECONDS
        try:
            start, end, offset, size = (
                int(fields[name]) for name in ("start", "end", "offset", "size")
            )
            camera, sha256 = fields["camera"], fields["sha256"]
            clip = cls(camera, start, end, offset, size, sha256, report)
            valid = (
                CAMERA.fullmatch(clip.camera)
                and re.fullmatch(r"[0-9a-f]{64}", clip.sha256)
                and 0 < start <= end <= start + longest
                and end < 2**32
                and abs(offset) <= 15 * 3600
                and size > 0
            )
        except (KeyError, ValueError):
            valid = False
        if not valid:
            raise Refused(400, "That is not a clip")
        if size > MAX_CLIP_BYTES:
            raise Refused(413, "The clip is too large")
        return clip

    def names(self) -> Any:
        """Where it may be saved. The later ones are for when a name is taken."""
        start, end = (
            time.gmtime(moment + self.offset) for moment in (self.start, self.end)
        )
        day = time.strftime("%Y-%m-%d", start)
        name = time.strftime("%Y-%m-%d %H-%M-%S to ", start)
        name += time.strftime("%H-%M-%S", end) + f" {self.camera}"
        folder, kind = (REPORTS, "zip") if self.report else (self.camera, "mp4")
        yield f"{folder}/{day}/{name}.{kind}"
        for number in range(2, 100):
            yield f"{folder}/{day}/{name} ({number}).{kind}"


def file_hash(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


class Shelf:
    """The clips on the NAS."""

    def __init__(
        self, folder: Path, keep_days: int, max_bytes: int, reserve: int = GB
    ) -> None:
        self._folder = folder
        self._incoming = folder / ".incoming"
        self._keep_days = keep_days
        self._max_bytes = max_bytes
        # Left free for whatever else is on the disk
        self._reserve = reserve
        self._lock = threading.Lock()
        # When each clip arrived by the NAS's own clock, and its size
        self._saved: dict[Path, tuple[float, int]] = {}
        shutil.rmtree(self._incoming, ignore_errors=True)
        self._incoming.mkdir(parents=True)
        self.clean_up()

    def clean_up(self) -> None:
        """Delete what is older than KEEP_DAYS, and look at what is there."""
        with self._lock:
            self._saved = {}
            for path in self._folder.glob("*/*/*.*"):
                if SAVED.fullmatch(path.relative_to(self._folder).as_posix()):
                    with contextlib.suppress(FileNotFoundError):
                        details = path.stat()
                        self._saved[path] = (details.st_mtime, details.st_size)
            limit = time.time() - self._keep_days * DAY
            for path, (arrived, _) in list(self._saved.items()):
                if arrived < limit:
                    self._delete(path)

    def _delete(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        del self._saved[path]
        with contextlib.suppress(OSError):  # not empty yet
            path.parent.rmdir()

    def _make_room(self, size: int) -> None:
        used = sum(each for _, each in self._saved.values())
        free = shutil.disk_usage(self._folder).free
        missing = max(used + size - self._max_bytes, size + self._reserve - free)
        limit = time.time() - SAFE_DAYS * DAY
        old = sorted(
            (arrived, path, each)
            for path, (arrived, each) in self._saved.items()
            if arrived < limit
        )
        if missing > sum(each for *_, each in old):
            raise Refused(507, "There is no room left for clips on the TrueNAS")
        for _, path, each in old:
            if missing <= 0:
                break
            self._delete(path)
            missing -= each

    def has(self, clip: Clip) -> bool:
        """Whether this same clip is here. Makes sure there is room if it is not."""
        for name in clip.names():
            path = self._folder / name
            if not path.exists():
                break
            if path.stat().st_size == clip.size and file_hash(path) == clip.sha256:
                return True
        with self._lock:
            self._make_room(clip.size)
        return False

    def add(self, clip: Clip, source: Any) -> None:
        with self._lock:
            self._make_room(clip.size)
        temporary = self._incoming / secrets.token_hex(8)
        try:
            self._receive(clip, source, temporary)
            self._keep(clip, temporary)
        finally:
            temporary.unlink(missing_ok=True)

    @staticmethod
    def _receive(clip: Clip, source: Any, path: Path) -> None:
        found, left = hashlib.sha256(), clip.size
        with path.open("xb") as file:
            while left and (chunk := source.read(min(CHUNK, left))):
                file.write(chunk)
                found.update(chunk)
                left -= len(chunk)
            file.flush()
            os.fsync(file.fileno())
        if left or found.hexdigest() != clip.sha256:
            raise Refused(422, "The clip arrived damaged")

    def _keep(self, clip: Clip, temporary: Path) -> None:
        for name in clip.names():
            path = self._folder / name
            with self._lock:
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    # Unlike a rename, this never replaces a clip that is there.
                    os.link(temporary, path)
                except FileExistsError:
                    continue
                self._saved[path] = (time.time(), clip.size)
            for folder in (path.parent, path.parent.parent, self._folder):
                descriptor = os.open(folder, os.O_RDONLY)
                try:
                    os.fsync(descriptor)  # so that a power cut doesn't lose the name
                finally:
                    os.close(descriptor)
            return
        raise Refused(409, "There are too many clips with that time")

    def summary(self) -> dict[str, int]:
        with self._lock:
            used = sum(size for _, size in self._saved.values())
            reports = sum(path.suffix == ".zip" for path in self._saved)
            return {
                "clips": len(self._saved) - reports,
                "reports": reports,
                "bytes": used,
                "limit": self._max_bytes,
            }


def proof(key: bytes, side: str, nonce: str, fingerprint: str) -> str:
    """Shows that a side knows the code, and which certificate it sees.

    Somebody in between would show the sender another certificate, so the proof would
    not match. The code itself is never sent.
    """
    text = f"{side}|{nonce}|{fingerprint}"
    return hmac.new(key, text.encode(), "sha256").hexdigest()


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Door:
    """Lets one computer in. Connecting another one ends the first one's access."""

    def __init__(self, folder: Path, fingerprint: str) -> None:
        self._saved = folder / "sender.json"
        self._fingerprint = fingerprint
        self._lock = threading.Lock()
        try:
            self._token = json.loads(self._saved.read_text())["token"]
        except FileNotFoundError:
            self._token = None
        self._new_code()

    def _new_code(self) -> None:
        self._attempts = 0
        self.code = "".join(secrets.choice(LETTERS) for _ in range(CODE_LENGTH))
        shown = "-".join(re.findall("....", self.code))
        if self._token:
            print("A computer is connected. To connect another one instead,", end=" ")
        else:
            print("To connect the computer with the clips,", end=" ")
        print(f"enter this code there: {shown}")

    def pair(self, body: dict[str, Any]) -> dict[str, str]:
        nonce, given = str(body.get("nonce", "")), str(body.get("proof", ""))
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise Refused(400, "The computer sent something unreadable")
        with self._lock:  # one at a time, so guesses cannot overtake the count
            key = hashlib.pbkdf2_hmac(
                "sha256", self.code.encode(), nonce.encode(), ROUNDS
            )
            wanted = proof(key, "sender", nonce, self._fingerprint)
            if not hmac.compare_digest(wanted.encode(), given.encode()):
                self._attempts += 1
                if self._attempts >= MAX_ATTEMPTS:
                    print("Too many wrong codes.")
                    self._new_code()
                raise Refused(
                    403, "That code is not right. Use the newest one in the app's log"
                )
            token = secrets.token_urlsafe(32)
            temporary = self._saved.with_suffix(".tmp")
            temporary.write_text(json.dumps({"token": digest(token)}))
            temporary.replace(self._saved)
            self._token = digest(token)
            print("Connected.")
            self._new_code()
        return {
            "token": token,
            "proof": proof(key, "truenas", nonce, self._fingerprint),
        }

    @property
    def connected(self) -> bool:
        return bool(self._token)

    def knows(self, token: str) -> bool:
        return bool(self._token) and hmac.compare_digest(self._token, digest(token))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    server: "Receiver"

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

    def do_GET(self) -> None:
        self._answer({"/v1/status": self._status})

    def do_POST(self) -> None:
        self._answer(
            {"/v1/pair": self._pair, "/v1/clip": self._offer, "/v1/report": self._offer}
        )

    def do_PUT(self) -> None:
        self._answer({"/v1/clip": self._save, "/v1/report": self._save})

    def _answer(self, actions: dict[str, Any]) -> None:
        path = self.path.partition("?")[0]
        try:
            if path != "/v1/pair":
                token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if not self.server.door.knows(token):
                    raise Refused(401, "This computer is not connected")
            if path not in actions:
                raise Refused(404, "Not found")
            status, answer = 200, actions[path]()
        except Refused as error:
            status, answer = error.status, {"error": str(error)}
            self.close_connection = True  # there may be a clip still on its way
        except OSError as error:
            print(f"Could not save: {error}")
            status, answer = 500, {"error": "The TrueNAS could not save the clip"}
            self.close_connection = True
        body = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _length(self) -> int:
        length = self.headers.get("Content-Length", "0")
        return int(length) if length.isdecimal() else 0

    def _pair(self) -> dict[str, str]:
        try:
            body = json.loads(self.rfile.read(min(self._length(), 4096)))
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Refused(400, "The computer sent something unreadable")
        return self.server.door.pair(body)

    def _status(self) -> dict[str, int]:
        return self.server.shelf.summary()

    def _clip(self) -> Clip:
        path, _, query = self.path.partition("?")
        return Clip.from_query(query, report=path == "/v1/report")

    def _offer(self) -> dict[str, bool]:
        """Asked before a clip is sent, so that none is sent for nothing."""
        clip = self._clip()
        return {"have": self.server.shelf.has(clip)}

    def _save(self) -> dict[str, bool]:
        clip = self._clip()
        if self._length() != clip.size:
            raise Refused(400, "That is not a clip")
        self.server.shelf.add(clip, self.rfile)
        return {"have": True}

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Receiver(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], shelf: Shelf, state: Path) -> None:
        certificate = make_certificate(state)
        self.encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.encryption.minimum_version = ssl.TLSVersion.TLSv1_2
        self.encryption.load_cert_chain(certificate, certificate.with_suffix(".key"))
        plain = ssl.PEM_cert_to_DER_cert(certificate.read_text())
        self.door = Door(state, hashlib.sha256(plain).hexdigest())
        self.shelf = shelf
        self._places = threading.Lock()
        self._connected: Counter[str] = Counter()
        super().__init__(address, Handler)

    def process_request(self, request: Any, client_address: Any) -> None:
        with self._places:
            full = self._connected.total() >= MAX_CONNECTIONS
            if full or self._connected[client_address[0]] >= MAX_FROM_ONE:
                self.shutdown_request(request)
                return
            self._connected[client_address[0]] += 1
        super().process_request(request, client_address)

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._places:
                self._connected[client_address[0]] -= 1
                self._connected += Counter()  # forgets those with none

    def handle_error(self, request: Any, client_address: Any) -> None:
        error = sys.exception()
        # A computer that loses its network ends a request this way.
        if not isinstance(error, OSError):
            print(f"A request failed: {error!r}")


def make_certificate(folder: Path) -> Path:
    """Made once. The sender remembers exactly this one."""
    certificate = folder / "receiver.pem"
    if not certificate.exists():
        key, new = certificate.with_suffix(".key"), certificate.with_suffix(".new")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-noenc", "-days", "7300"]
            + ["-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=Secure Home"]
            + ["-keyout", str(key), "-out", str(new)],
            check=True,
            capture_output=True,
        )
        new.replace(certificate)
    return certificate


def setting(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip() or str(default)
    if not value.isdecimal() or int(value) < 1:
        sys.exit(f"{name} has to be a whole number, 1 or more")
    return int(value)


def show(receiver: Receiver, path: Path) -> None:
    """Give the command center's page the code, and how much is here."""
    written = 0.0
    before = None
    while True:
        now = receiver.shelf.summary() | {
            "code": "-".join(re.findall("....", receiver.door.code)),
            "connected": receiver.door.connected,
        }
        if now != before or time.monotonic() - written > SHOW_SECONDS:
            temporary = path.with_suffix(".tmp")
            try:
                temporary.touch(0o600)
                temporary.write_text(json.dumps(now))
                temporary.replace(path)
            except OSError as error:
                print(f"The page can't be told: {error}")
            before, written = now, time.monotonic()
        time.sleep(2)


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    os.umask(0o022)
    keep_days, max_gb = setting("KEEP_DAYS", 90), setting("MAX_GB", 200)
    shelf = Shelf(CLIPS, keep_days, max_gb * GB, setting("FREE_GB", 1) * GB)

    def look_after() -> None:
        while True:
            time.sleep(CLEAN_UP_SECONDS)
            try:
                shelf.clean_up()
            except OSError as error:
                print(f"Could not clean up: {error}")

    threading.Thread(target=look_after, daemon=True).start()
    held = shelf.summary()
    print(f"Holding {held['clips']} clips, {held['bytes'] / GB:.1f} of {max_gb} GB")
    receiver = Receiver(("", PORT), shelf, STATE)
    if shown := os.environ.get("SHOWN_ON_PAGE"):
        threading.Thread(target=show, args=(receiver, Path(shown)), daemon=True).start()
    receiver.serve_forever()


if __name__ == "__main__":
    main()
