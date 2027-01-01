"""Alerts, video and sounds for the Secure Home phone app: python3 -m secure_home.phones

This is the only part of the control center that a phone can reach. It answers over
an encrypted connection, only to phones that were connected with a code from the
System page, and only to the few requests the app makes. It runs without
administrator rights and asks the control center for pictures, video and sounds.
"""

import contextlib
import hashlib
import hmac
import http.client
import json
import logging
import re
import secrets
import shutil
import ssl
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from tapo_bridge import permit

from . import away, files, nas_cameras, overview, sounds, update

try:
    # Added by the Bluetooth sensor
    from . import alerts, silent
except ImportError:
    alerts = silent = None

logger = logging.getLogger(__name__)

PORT = 8790
CONTROL = ("127.0.0.1", 8080)
FRIGATE = ("127.0.0.1", 5000)
FOLDER = files.STATE.with_name("secure-home-phones")
CODE = files.RUN / "phone-code.json"
# Which phones hear alerts now, and until when the others did. In memory only.
HERE = Path("/run/secure-home-phones/here.json")
CODE_SECONDS = 600
MAX_ATTEMPTS = 5
# Slows down guessing. The app has to use the same number.
ROUNDS = 100_000
# No characters that are easy to mix up, because this gets typed into a phone.
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12

KEEP_ALERTS = 100
SPOOL_SECONDS = 0.5
# Tells the app that this computer is still there. Without it, silence could mean
# "all quiet" or "the alerts stopped working".
PING_SECONDS = 60
MAX_CONNECTIONS = 32
# Anyone on the Wi-Fi can open connections and say nothing. These limits keep places
# free for connected phones. The app uses fewer than this at once.
MAX_PER_ADDRESS = 12
MAX_STRANGERS = 16
HELLO_SECONDS = 10
MAX_BODY = 4096
CHUNK = 64 * 1024

CAMERA = r"[A-Za-z0-9_-]+"
FILES = (
    # A phone's address, who has the answer, and the address there
    (
        re.compile(r"/v1(/clips/[a-z][a-z0-9_]*/[\d+-]+\.(?:mp4|jpg|large\.jpg))"),
        CONTROL,
    ),
    (re.compile(r"/v1(/live/[a-z][a-z0-9_]*\.mp4)"), CONTROL),
    (re.compile(rf"/v1/frigate(/api/{CAMERA}/latest\.jpg)(?:\?[\w=&]*)?"), FRIGATE),
    (
        re.compile(
            r"/v1/frigate(/api/events/[\w.-]+/(?:clip\.mp4|snapshot\.jpg|thumbnail\.jpg))"
        ),
        FRIGATE,
    ),
)


class PairingError(ValueError):
    """The phone cannot be connected, with a reason to show."""


def _key(code: str, nonce: str) -> bytes:
    plain = "".join(filter(str.isalnum, code)).upper()
    return hashlib.pbkdf2_hmac("sha256", plain.encode(), nonce.encode(), ROUNDS)


def proof(key: bytes, side: str, nonce: str, fingerprint: str) -> str:
    """Shows that a side knows the code, and which certificate it sees.

    Somebody in between would show the phone another certificate, so the proof
    would not match. The code itself is never sent.
    """
    text = f"{side}|{nonce}|{fingerprint}"
    return hmac.new(key, text.encode(), "sha256").hexdigest()


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def phones() -> list[dict[str, Any]]:
    found = [files.read_json(path, {}) for path in FOLDER.glob("phone-*.json")]
    return sorted((p for p in found if "id" in p), key=lambda phone: phone["added"])


def away_address() -> str | None:
    """Where phones reach this computer from anywhere, if Tailscale is on."""
    if files.on_windows():
        return files.read_json(files.WINDOWS, {}).get("away")
    return away.address()


# Used by the control center, which has administrator rights


def view() -> dict[str, Any]:
    """The System page: who is connected, and the code if one is waiting."""
    now = time.time()
    code = files.read_json(CODE, {})
    known = phones()
    waiting = bool(code) and code_problem(code, known, now) is None
    here = files.read_json(HERE, {})
    return {
        "phones": [
            {key: phone[key] for key in ("id", "name", "added")}
            # "now", when it was last here, or None if it wasn't since the start
            | {"here": here.get(phone["id"])}
            for phone in known
        ],
        "code": "-".join(re.findall("....", code["code"])) if waiting else None,
        "minutes_left": round((code["expires"] - now) / 60) if waiting else None,
        "away": away_address(),
    }


def make_code(_body: dict[str, Any]) -> None:
    now = time.time()
    code = "".join(secrets.choice(LETTERS) for _ in range(CODE_LENGTH))
    waiting = {"code": code, "created": now, "expires": now + CODE_SECONDS}
    files.write_text(CODE, json.dumps(waiting), 0o640)
    shutil.chown(CODE, group="secure-home")


def remove(body: dict[str, Any]) -> None:
    """The phone is refused from its next request on, and its open ones are ended."""
    number = str(body.get("id"))
    if not re.fullmatch(r"[0-9a-f]{16}", number):
        raise ValueError("There is no phone like that")
    update.remove_everywhere(FOLDER / f"phone-{number}.json")


def code_problem(
    code: dict[str, Any], known: list[dict[str, Any]], now: float
) -> str | None:
    if not code or now > code["expires"] or now < code["created"] - 60:
        return f"Make a new code on the {files.computer()}'s System page"
    if any(phone["code_made"] == code["created"] for phone in known):
        return f"That code was already used. Make a new one on the {files.computer()}"
    return None


# The service itself


class Pairing:
    def __init__(self, fingerprint: str) -> None:
        self._fingerprint = fingerprint
        self._lock = threading.Lock()
        self._attempts: dict[float, int] = {}

    def pair(self, body: dict[str, Any], now: float) -> dict[str, str]:
        name = " ".join(str(body.get("name", "")).split())[:40] or "Phone"
        nonce, given = str(body.get("nonce", "")), str(body.get("proof", ""))
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise PairingError("The app sent something unreadable")
        with self._lock:  # one at a time, so guesses cannot overtake the count
            code = files.read_json(CODE, {})
            if problem := code_problem(code, phones(), now):
                raise PairingError(problem)
            tried = self._attempts.get(code["created"], 0)
            if tried >= MAX_ATTEMPTS:
                raise PairingError(
                    f"Too many wrong codes. Make a new one on the {files.computer()}"
                )
            self._attempts = {code["created"]: tried + 1}
            key = _key(code["code"], nonce)
            wanted = proof(key, "phone", nonce, self._fingerprint)
            if not hmac.compare_digest(wanted.encode(), given.encode()):
                raise PairingError("That code is not right")
            number, token = secrets.token_hex(8), secrets.token_urlsafe(32)
            phone = {
                "id": number,
                "name": name,
                "added": now,
                "code_made": code["created"],
                "token": _digest(token),
            }
            files.write_json(FOLDER / f"phone-{number}.json", phone)
        logger.info("A phone was connected: %s", name)
        answer = proof(key, "laptop", nonce, self._fingerprint)
        return {"token": token, "proof": answer}


class Listeners:
    """Which phones wait for alerts, so that the owner can see that alerts reach them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: Counter[str] = Counter()
        self._left: dict[str, float] = {}

    @contextlib.contextmanager
    def listening(self, phone: str) -> Iterator[None]:
        self._change(phone, 1)
        try:
            yield
        finally:
            self._change(phone, -1)

    def _change(self, phone: str, by: int) -> None:
        with self._lock:
            self._open[phone] += by
            self._left[phone] = time.time()
            here = {
                one: "now" if self._open[one] > 0 else left
                for one, left in self._left.items()
            }
            try:
                files.write_json(HERE, here)
            except OSError as error:  # the alerts matter more
                logger.warning("Could not save which phones are here: %s", error)


class AlertBoard:
    """Every alert the sensors send, handed to phones the moment it arrives."""

    def __init__(self, spool: Path) -> None:
        self._spool = spool
        self._changed = threading.Condition()
        self._saved = FOLDER / "alerts.json"
        self.alerts: list[dict[str, Any]] = files.read_json(self._saved, [])
        self._forwarder = nas_cameras.Forwarder()

    def run(self) -> None:
        while True:
            try:
                self.collect()
            except OSError as error:
                logger.warning("Could not read new alerts: %s", error)
            time.sleep(SPOOL_SECONDS)

    def collect(self) -> None:
        found = []
        for path in sorted(self._spool.glob("*.json")):
            alert = files.read_json(path, None)
            path.unlink(missing_ok=True)
            if isinstance(alert, dict) and {"title", "text", "time"} <= alert.keys():
                found.append(alert)
        if not found:
            return
        with self._changed:
            for alert in found:
                # Milliseconds, and always more than the last, so that a phone can
                # ask for what it missed even if the clock was set back.
                last = self.alerts[-1]["id"] if self.alerts else 0
                alert["id"] = max(int(alert["time"] * 1000), last + 1)
                self.alerts.append(alert)
                self._forwarder.add(alert)
            del self.alerts[:-KEEP_ALERTS]
            self._changed.notify_all()
        files.write_json(self._saved, self.alerts)

    def newest(self) -> int:
        return self.alerts[-1]["id"] if self.alerts else 0

    def after(self, number: int, wait: float) -> list[dict[str, Any]]:
        def newer() -> list[dict[str, Any]]:
            return [alert for alert in self.alerts if alert["id"] > number]

        with self._changed:
            return self._changed.wait_for(newer, wait) or []


def _ask_control(path: str) -> Any:
    connection = http.client.HTTPConnection(*CONTROL, timeout=20)
    try:
        connection.request("GET", path)
        return json.load(connection.getresponse())
    finally:
        connection.close()


def _for_phone(address: str | None) -> str | None:
    """The address a phone uses for a picture or video, or None if it may not."""
    if not address:
        return None
    frigate = "http://{}:{}".format(*FRIGATE)
    path = "/v1/frigate" + address.removeprefix(frigate)
    if not address.startswith(frigate):
        path = f"/v1{address}"
    path = path if "latest.jpg" in path else path.partition("?")[0]
    return path if any(pattern.fullmatch(path) for pattern, _ in FILES) else None


def is_silent() -> bool:
    return bool(silent and silent.get())


def standby_holds() -> bool:
    """Whether this computer may use the cameras now. See standby.py."""
    return permit.is_given()


def home(board: AlertBoard) -> dict[str, Any]:
    """Everything the app's first page shows."""
    seen = _ask_control("/api/watch")
    health = overview.camera_health()
    return {
        "time": time.time(),
        "silent": is_silent(),
        # So that a TrueNAS knows that this laptop doesn't connect to the cameras
        "station": files.NAS_RUNS.exists(),
        "alerts": board.alerts[-30:][::-1],
        "cameras": [
            {
                "name": camera["name"],
                "time": camera["time"],
                "picture": _for_phone(camera["picture"]),
                "large": _for_phone(camera["large"]),
                # Whether the picture is from now, not from the last clip
                "current": camera.get("current", False),
                "live": f"/v1/live/{camera['name']}.mp4"
                if camera["can_go_live"]
                else None,
                "battery": health.get(camera["name"], {}).get("battery"),
            }
            for camera in seen["cameras"]
        ],
        "recordings": [
            {
                "camera": item["place"],
                "time": item["time"],
                "what": item["what"],
                "picture": _for_phone(item["picture"]),
                "clip": _for_phone(item["clip"]),
            }
            for item in seen["activity"]
            if item["kind"] == "camera" and _for_phone(item.get("clip"))
        ],
        "sounds": sounds.view(),
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    server: "PhoneServer"

    def setup(self) -> None:
        # Here, and not while accepting, so a slow caller only holds up itself.
        self.request.settimeout(HELLO_SECONDS)
        self.request = self.server.encryption.wrap_socket(
            self.request, server_side=True
        )
        super().setup()

    def finish(self) -> None:
        super().finish()
        with contextlib.suppress(OSError, ValueError):
            self.request.settimeout(2)
            self.request.unwrap()  # says goodbye, so an ending isn't taken for a fault
        self.request.close()

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        # Anything else, such as -1, would be read until the memory is full.
        if not re.fullmatch(r"\d{1,4}", length) or int(length) > MAX_BODY:
            self.close_connection = True
            self._send_json(400, {"error": "The app sent something unreadable"})
            return
        raw = self.rfile.read(int(length))
        if match := re.fullmatch(r"/v1/sounds/(play|stop)", self.path):
            self._send_sound(match[1], raw)
            return
        if self.path != "/v1/pair":
            self._send_json(404, {"error": "Not found"})
            return
        try:
            body = json.loads(raw)
            if not isinstance(body, dict):
                raise PairingError("The app sent something unreadable")
            answer = self.server.pairing.pair(body, time.time())
        except PairingError as error:
            self._send_json(403, {"error": str(error)})
        except ValueError:
            self._send_json(400, {"error": "The app sent something unreadable"})
        else:
            self._send_json(200, answer | {"newest": self.server.board.newest()})

    def _send_sound(self, action: str, raw: bytes) -> None:
        """Play or stop a sound. The control center checks which one and where."""
        if self._phone() is None:
            self._send_json(401, {"error": "This phone is not connected"})
            return
        kind = {"Content-Type": "application/json"}
        # Answers when the sound has ended, and a camera may have to wake up first.
        link = http.client.HTTPConnection(*CONTROL, timeout=90)
        try:
            link.request("POST", f"/api/sounds/{action}", raw, kind)
            answer = link.getresponse()
            self._send_json(answer.status, json.load(answer))
        except (OSError, ValueError, http.client.HTTPException) as error:
            logger.warning("The control center did not answer: %s", error)
            self._send_json(503, {"error": "Secure Home is still starting"})
        finally:
            link.close()

    def do_GET(self) -> None:
        phone = self._phone()
        if phone is None:
            self._send_json(401, {"error": "This phone is not connected"})
        elif self.path == "/v1/standby":
            # For a TrueNAS that would take over the cameras
            self._send_json(200, {"holding": standby_holds()})
        elif self.path == "/v1/home":
            try:
                self._send_json(200, home(self.server.board))
            except (OSError, ValueError, http.client.HTTPException) as error:
                logger.warning("The control center did not answer: %s", error)
                self._send_json(
                    503, {"error": f"The {files.computer()} is still starting"}
                )
        elif match := re.fullmatch(r"/v1/alerts\?after=(\d{1,15})", self.path):
            self._send_alerts(int(match[1]), phone)
        else:
            for pattern, place in FILES:
                if match := pattern.fullmatch(self.path):
                    query = self.path.partition("?")[2]
                    path = f"{match[1]}?{query}" if query else match[1]
                    self._pass_on(place, path, phone)
                    return
            self._send_json(404, {"error": "Not found"})

    def _phone(self) -> str | None:
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        given = _digest(token)
        for phone in phones():
            if hmac.compare_digest(phone["token"], given):
                self.server.places.welcome(self.client_address[0])
                return phone["id"]
        return None

    @staticmethod
    def _still_welcome(phone: str) -> bool:
        return (FOLDER / f"phone-{phone}.json").exists()

    def _send_alerts(self, after: int, phone: str) -> None:
        """Stay connected and send one line for each alert, as it happens."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        board = self.server.board
        if after > board.newest():  # the laptop was set up again
            after = 0
        with self.server.listeners.listening(phone):
            self._keep_sending(after, phone)

    def _keep_sending(self, after: int, phone: str) -> None:
        board = self.server.board
        said, quiet = 0.0, None
        while self._still_welcome(phone):
            now = time.monotonic()
            if quiet != is_silent() or now - said >= PING_SECONDS:
                quiet, said = is_silent(), now
                # The app keeps this address for when the phone leaves the network.
                there = away_address()
                self._send_line({"silent": quiet} | ({"away": there} if there else {}))
            for alert in board.after(after, 5):
                after = alert["id"]
                # The phone's own clock may be wrong when there is no internet.
                age = max(round(time.time() - alert["time"]), 0)
                self._send_line({"alert": alert, "age": age})

    def _send_line(self, data: dict[str, Any]) -> None:
        self.wfile.write(json.dumps(data).encode() + b"\n")

    def _pass_on(self, place: tuple[str, int], path: str, phone: str) -> None:
        # The camera can take half a minute to wake up for live video.
        source = http.client.HTTPConnection(*place, timeout=45)
        try:
            source.request("GET", path)
            answer = source.getresponse()
            length = answer.getheader("Content-Length")
        except (OSError, http.client.HTTPException) as error:
            logger.warning("Nothing to pass on from %s: %s", path, error)
            source.close()
            self._send_json(503, {"error": f"The {files.computer()} is still starting"})
            return
        try:
            self.send_response(answer.status)
            kind = answer.getheader("Content-Type", "application/octet-stream")
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            if length:
                self.send_header("Content-Length", length)
            else:
                self.send_header("Connection", "close")
            self.end_headers()
            checked = time.monotonic()
            while chunk := answer.read1(CHUNK):
                self.wfile.write(chunk)
                if time.monotonic() - checked > 2:
                    checked = time.monotonic()
                    if not self._still_welcome(phone):
                        self.close_connection = True
                        return
        except http.client.HTTPException as error:
            logger.warning("Lost %s: %s", path, error)
            self.close_connection = True
        finally:
            source.close()  # lets the camera sleep again

    def _send_json(self, code: int, data: Any) -> None:
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Places:
    """Who may open another connection, so that strangers can't take them all."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: Counter[str] = Counter()
        self._known: set[str] = set()

    def welcome(self, address: str) -> None:
        """A connected phone uses this address."""
        with self._lock:
            self._known.add(address)

    def take(self, address: str) -> bool:
        with self._lock:
            strangers = sum(
                count for one, count in self._open.items() if one not in self._known
            )
            # From this computer itself come only connections that another program
            # passes on, and that one applies the limits per address.
            limited = address != "127.0.0.1" and (
                self._open[address] >= MAX_PER_ADDRESS
                or (address not in self._known and strangers >= MAX_STRANGERS)
            )
            if limited or self._open.total() >= MAX_CONNECTIONS:
                return False
            self._open[address] += 1
            return True

    def leave(self, address: str) -> None:
        with self._lock:
            self._open[address] -= 1
            if not self._open[address]:
                del self._open[address]


class PhoneServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], board: AlertBoard) -> None:
        certificate = make_certificate()
        self.encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.encryption.minimum_version = ssl.TLSVersion.TLSv1_2
        self.encryption.load_cert_chain(certificate, certificate.with_suffix(".key"))
        plain = ssl.PEM_cert_to_DER_cert(certificate.read_text())
        self.fingerprint = hashlib.sha256(plain).hexdigest()
        self.pairing = Pairing(self.fingerprint)
        self.board = board
        self.places = Places()
        self.listeners = Listeners()
        super().__init__(address, Handler)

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
        # A phone that walks out of range ends every request this way.
        logger.debug("A phone's request ended early", exc_info=True)


def make_certificate() -> Path:
    """This computer's own certificate, made once. The app remembers exactly this one."""
    certificate = FOLDER / "laptop.pem"
    if not certificate.exists():
        key, new = certificate.with_suffix(".key"), certificate.with_suffix(".new")
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-noenc", "-days", "7300"]
            + ["-pkeyopt", "ec_paramgen_curve:prime256v1", "-subj", "/CN=Secure Home"]
            + ["-keyout", str(key), "-out", str(new)],
            check=True,
            capture_output=True,
        )
        key.chmod(0o600)
        new.replace(certificate)
    return certificate


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if alerts is None:
        logger.warning("The sensors' alert files are missing, so there are no alerts")
    board = AlertBoard(files.RUN / "alerts")
    threading.Thread(target=board.run, daemon=True).start()
    PhoneServer(("", PORT), board).serve_forever()


if __name__ == "__main__":
    main()
