"""Alerts, clips and live video for the Secure Home phone app, from the TrueNAS.

The app can't tell this from the laptop: it is the same protocol as in
usb-os/secure_home/phones.py, with a code and a certificate of its own. At home the
phone comes over the local network. Everywhere else it comes through Tailscale, an
encrypted tunnel that the container "tunnel" in app.yaml keeps open. That one passes
on two ports and nothing else.
"""

import contextlib
import hashlib
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import ssl
import threading
import time
from pathlib import Path
from typing import Any

import center
import known

PORT = 8790
CODE_SECONDS = 600
MAX_CODE_TRIES = 5
# No characters that are easy to mix up, because this gets typed into a phone.
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 12
MAX_PHONES = 20
# Tells the app that this computer is still there.
PING_SECONDS = 60

# Written by the tunnel every half minute. An older one means that it stopped.
TUNNEL = Path("/tunnel/status.json")
TUNNEL_SECONDS = 180
TUNNEL_NETWORK = ipaddress.ip_network("100.64.0.0/10")

# What a laptop may ask of the cameras here, as it would ask its own
BRIDGE = re.compile(
    r"/bridge/(?:status|motion\?after=\d{1,15}&wait=\d{1,2}"
    r"|live/[a-z][a-z0-9_]*\.ts(?:\?recording)?)"
)
CLIP = re.compile(r"/clips/[a-z][a-z0-9_]*/[\d+-]+\.mp4")
SPEAKER = re.compile(r"/v1/station/bridge/speak/[a-z][a-z0-9_]*")
MAX_SOUND = 2_000_000


def tunnel() -> dict[str, Any]:
    """The address for away from home, or the link that turns the tunnel on."""
    try:
        fresh = time.time() - TUNNEL.stat().st_mtime < TUNNEL_SECONDS
    except OSError:
        fresh = False
    status = center.read_json(TUNNEL, None) if fresh else None
    if not isinstance(status, dict):
        return {"running": False, "address": None, "link": None}
    address = None
    if status.get("BackendState") == "Running":
        for each in status.get("TailscaleIPs") or []:
            with contextlib.suppress(ValueError):
                if ipaddress.IPv4Address(each) in TUNNEL_NETWORK:
                    address = each
    link = str(status.get("AuthURL") or "")
    # It becomes a link on the page, so nothing but a website may get through.
    link = link if not address and re.fullmatch(r"https?://[\w.:/?=&%-]+", link) else ""
    return {"running": True, "address": address, "link": link or None}


class Phones:
    """The phones that were connected with a code, and the code that is waiting."""

    def __init__(self, folder: Path, fingerprint: str) -> None:
        self._saved = folder / "phones.json"
        self._fingerprint = fingerprint
        self._lock = threading.Lock()
        self._phones: list[dict[str, Any]] = center.read_json(self._saved, [])
        self._code: str | None = None
        self._made = 0.0
        self._tries = 0

    def view(self) -> dict[str, Any]:
        with self._lock:
            left = self._left()
            code = self._code if left > 0 else None
            return {
                "phones": [
                    {key: phone[key] for key in ("id", "name", "added")}
                    for phone in self._phones
                ],
                "code": "-".join(re.findall("....", code)) if code else None,
                "seconds_left": round(left) if code else None,
                "tunnel": tunnel(),
            }

    def _left(self) -> float:
        return self._made + CODE_SECONDS - time.monotonic() if self._code else 0

    def make_code(self) -> None:
        with self._lock:
            if len(self._phones) >= MAX_PHONES:
                raise center.Refused(400, "Remove a phone that is no longer used first")
            self._code = "".join(secrets.choice(LETTERS) for _ in range(CODE_LENGTH))
            self._made, self._tries = time.monotonic(), 0

    def remove(self, number: Any) -> None:
        """It is refused from its next request on, and its open ones are ended."""
        with self._lock:
            left = [phone for phone in self._phones if phone["id"] != number]
            if len(left) == len(self._phones):
                raise center.Refused(404, "There is no phone like that")
            center.write_json(self._saved, left)
            self._phones = left

    def knows(self, token: str) -> bool:
        given = center.digest(token)
        with self._lock:
            tokens = [phone["token"] for phone in self._phones]
        return any(hmac.compare_digest(each, given) for each in tokens)

    def find(self, token: str) -> dict[str, Any] | None:
        given = center.digest(token)
        with self._lock:
            for phone in self._phones:
                if hmac.compare_digest(phone["token"], given):
                    return phone
        return None

    def has(self, number: str) -> bool:
        with self._lock:
            return any(phone["id"] == number for phone in self._phones)

    def only_pc(self, number: str) -> None:
        """One Windows PC at a time. An earlier connection of it is of no use."""
        with self._lock:
            old = [
                phone["id"]
                for phone in self._phones
                if phone.get("pc") and phone["id"] != number
            ]
        for one in old:
            self.forget(one)

    def forget(self, number: str) -> None:
        with contextlib.suppress(center.Refused):
            self.remove(number)

    def is_laptop(self, token: str) -> bool:
        given = center.digest(token)
        with self._lock:
            return any(
                phone.get("laptop") and hmac.compare_digest(phone["token"], given)
                for phone in self._phones
            )

    def pair(self, body: dict[str, Any]) -> dict[str, str]:
        """Each side proves that it knows the code. Neither sends it."""
        name = " ".join(str(body.get("name", "")).split())[:40] or "Phone"
        nonce, given = str(body.get("nonce", "")), str(body.get("proof", ""))
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            raise center.Refused(400, "The app sent something unreadable")
        with self._lock:  # one at a time, so guesses cannot overtake the count
            if self._left() <= 0:
                raise center.Refused(403, "Make a new code on the TrueNAS page")
            if self._tries >= MAX_CODE_TRIES:
                raise center.Refused(
                    403, "Too many wrong codes. Make a new one on the TrueNAS page"
                )
            self._tries += 1
            key = hashlib.pbkdf2_hmac(
                "sha256", self._code.encode(), nonce.encode(), center.ROUNDS
            )
            wanted = center.proof(key, "phone", nonce, self._fingerprint)
            if not hmac.compare_digest(wanted.encode(), given.encode()):
                raise center.Refused(403, "That code is not right")
            token = secrets.token_urlsafe(32)
            phone = {
                "id": secrets.token_hex(8),
                "name": name,
                "added": time.time(),
                "token": center.digest(token),
                # May hand over its cameras, and gets their video
                "laptop": body.get("kind") in ("laptop", "pc"),
                # Runs the cameras itself, and this TrueNAS stands by
                "pc": body.get("kind") == "pc",
            }
            center.write_json(self._saved, [*self._phones, phone])
            self._phones.append(phone)
            self._code = None
        print("A phone was connected")
        answer = center.proof(key, "laptop", nonce, self._fingerprint)
        return {"token": token, "proof": answer}


def for_app(path: str | None) -> str | None:
    """The app's address for something on the TrueNAS page."""
    return path and "/v1" + path.removeprefix("/laptop")


def home(laptop: center.Laptop) -> dict[str, Any]:
    """The app's first page. Without the laptop, what was last known and the alerts."""
    with contextlib.suppress(
        center.NoAnswer, OSError, ValueError, http.client.HTTPException
    ):
        laptop.look()
    seen = laptop.view()
    data = {
        "time": seen["time"],
        "silent": seen["silent"],
        "alerts": seen["alerts"][:30],
        "cameras": [
            camera
            | {key: for_app(camera[key]) for key in ("picture", "large")}
            | {"live": for_app(camera["live"]) if seen["connected"] else None}
            | {"current": camera["current"] and seen["connected"]}
            for camera in seen["cameras"]
        ],
        "recordings": [
            item | {key: for_app(item[key]) for key in ("picture", "clip")}
            for item in seen["recordings"]
            if item["clip"]
        ],
    }
    if laptop.sounds and seen["connected"]:
        data["sounds"] = laptop.sounds
    return data


class PhoneHandler(center.Handler):
    server: "PhoneServer"

    def finish(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            self.wfile.flush()
            self.request.settimeout(2)
            self.request.unwrap()  # says goodbye, so an ending isn't taken for a fault
        super().finish()

    def _token(self) -> str:
        return self.headers.get("Authorization", "").removeprefix("Bearer ")

    def _get(self) -> None:
        if not self._known():
            raise center.Refused(401, "This phone is not connected")
        if self.path == "/v1/home":
            self._send_json(200, home(self.server.laptop))
        elif match := re.fullmatch(r"/v1/alerts\?after=(\d{1,15})", self.path):
            self._send_alerts(int(match[1]))
        elif self.path.startswith("/v1/station"):
            self._send_station(self.path.removeprefix("/v1/station"))
        else:
            self._send_media(self.path.removeprefix("/v1"))

    # For a laptop that handed its cameras over

    def _check_laptop(self) -> None:
        if not self.server.door.is_laptop(self._token()):
            raise center.Refused(403, "Only the laptop may do that")

    def _send_station(self, path: str) -> None:
        self._check_laptop()
        station = self.server.station
        if path == "":
            self._send_json(200, station.view())
        elif path == "/cameras":
            quality = station.get("/api/cameras/quality")["cameras"]
            hosts = station.get("/api/cameras")
            data = {
                name: {"host": host, "quality": quality.get(name, {}).get("quality")}
                for name, host in hosts.items()
            }
            self._send_json(200, {"cameras": data})
        elif path == "/clips":
            self._send_json(200, {"clips": station.get("/api/clips")})
        elif BRIDGE.fullmatch(path):
            self._pass_program("GET", path.removeprefix("/bridge"))
        elif CLIP.fullmatch(path):
            # Recorded here, also while the page shows what the Windows PC has
            self._pass_program("GET", path, place="control")
        else:
            raise center.Refused(404, "Not found")

    def _pass_program(
        self, method: str, path: str, body: bytes | None = None, place: str = "bridge"
    ) -> None:
        kind = {"Content-Type": "audio/ogg"} if body else {}
        station = self.server.station
        with station.ask(method, path, body, kind, place, 95) as answer:
            length = answer.getheader("Content-Length")
            if not length:
                self.close_connection = True
            self._begin(
                answer.status,
                answer.getheader("Content-Type", "application/octet-stream"),
                {"Content-Length": length} if length else {"Connection": "close"},
            )
            while chunk := answer.read1(center.CHUNK):
                self.wfile.write(chunk)

    def do_DELETE(self) -> None:
        def stop() -> None:
            if not self._known() or not SPEAKER.fullmatch(self.path):
                raise center.Refused(404, "Not found")
            self._check_laptop()
            self._pass_program("DELETE", self.path.removeprefix("/v1/station/bridge"))

        self._run(stop)

    def _post_station(self, path: str, body: dict[str, Any]) -> None:
        self._check_laptop()
        station = self.server.station
        if path == "/start":
            for address in list(body.get("near") or [])[:3]:
                station.turn_on(str(address))
        elif path in ("/cameras/add", "/cameras/remove", "/cameras/quality"):
            station.change(f"/api{path}", body)
        elif path == "/alert":
            # What the laptop's own sensors noticed
            self.server.laptop.say(
                str(body.get("title")),
                str(body.get("text")),
                urgent=body.get("urgent") is True,
                quiet=body.get("quiet") is True,
            )
        else:
            raise center.Refused(404, "Not found")
        self._send_json(200, {})

    def _post_standby(self, path: str, body: dict[str, Any]) -> None:
        """For the Windows PC, which runs the cameras while it is on."""
        phone = self.server.door.find(self._token()) or {}
        if not phone.get("pc"):
            raise center.Refused(403, "Only the Windows PC may do that")
        standby, answer = self.server.standby, {}
        if path == "/start":
            try:
                answer = standby.start(phone["id"], body)
            except (center.Refused, center.NoAnswer):
                self.server.door.forget(phone["id"])
                raise
        elif path == "":
            answer = standby.ask(body)
        elif path == "/cameras":
            standby.take_list(body)
        elif path == "/leave":
            standby.leave()
        elif path == "/end":
            standby.end()
        else:
            raise center.Refused(404, "Not found")
        self._send_json(200, answer)

    def _speak(self) -> None:
        length = self.headers.get("Content-Length", "")
        if not re.fullmatch(r"\d{1,7}", length) or int(length) > MAX_SOUND:
            self.close_connection = True
            raise center.Refused(400, "That is not readable")
        # Before reading, because it can be large
        if not self._known() or not self.server.door.is_laptop(self._token()):
            self.close_connection = True
            raise center.Refused(401, "Only the laptop may do that")
        sound = self.rfile.read(int(length))
        self._pass_program("POST", self.path.removeprefix("/v1/station/bridge"), sound)

    def _post(self) -> None:
        if SPEAKER.fullmatch(self.path):
            self._speak()
            return
        if self.path == "/v1/standby/known":
            # Before reading, because it can be large
            if not (self.server.door.find(self._token()) or {}).get("pc"):
                self.close_connection = True
                raise center.Refused(401, "Only the Windows PC may do that")
            self._send_json(200, known.take(known.read_large(self)))
            return
        body = self._read_body()
        if self.path == "/v1/pair":
            answer = self.server.door.pair(body)
            newest = self.server.laptop.view()["alerts"][:1]
            number = newest[0]["id"] if newest else 0
            self._send_json(200, answer | {"newest": number})
        elif not self._known():
            raise center.Refused(401, "This phone is not connected")
        elif self.path in ("/v1/sounds/play", "/v1/sounds/stop"):
            # The laptop checks which sound, and where. It answers when the sound has
            # ended, and a camera may have to wake up first.
            with self.server.laptop.fetch(self.path, 95, body) as answer:
                self._send_json(answer.status, center.read_answer(answer))
        elif self.path.startswith("/v1/standby"):
            self._post_standby(self.path.removeprefix("/v1/standby"), body)
        elif self.path.startswith("/v1/station"):
            self._post_station(self.path.removeprefix("/v1/station"), body)
        else:
            raise center.Refused(404, "Not found")

    def _send_alerts(self, after: int) -> None:
        """Stay connected and send one line for each alert, as it happens."""
        self._begin(200, "application/x-ndjson", {"Connection": "close"})
        self.close_connection = True
        laptop = self.server.laptop
        seen = laptop.view()
        if after > (seen["alerts"][0]["id"] if seen["alerts"] else 0):
            after = 0  # this app was installed again
        said, quiet = 0.0, None
        while self._known():
            silent, now = laptop.silent, time.monotonic()
            if quiet != silent or now - said >= PING_SECONDS:
                quiet, said = silent, now
                # The app keeps this address for when the phone leaves home.
                away = tunnel()["address"]
                self._send_line({"silent": quiet} | ({"away": away} if away else {}))
            for alert in laptop.alerts_after(after, 5):
                after = alert["id"]
                age = max(round(time.time() - alert["time"]), 0)
                self._send_line({"alert": alert, "age": age})

    def _send_line(self, data: dict[str, Any]) -> None:
        self.wfile.write(json.dumps(data).encode() + b"\n")


class PhoneServer(center.Server):
    """Answers the app, with the same certificate as the page."""

    def __init__(self, address: tuple[str, int], page: "center.Center") -> None:
        self.door = page.phones
        self.laptop = page.laptop
        self.station = page.station
        self.standby = page.standby
        self.cache = page.cache
        super().__init__(address, PhoneHandler, page.encryption)


def fingerprint(certificate: Path) -> str:
    plain = ssl.PEM_cert_to_DER_cert(certificate.read_text())
    return hashlib.sha256(plain).hexdigest()
