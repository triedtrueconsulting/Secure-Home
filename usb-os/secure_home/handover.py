"""Hands this laptop's cameras over to a TrueNAS, and keeps their list the same.

Part of the control center, which has administrator rights. See nas_cameras.py.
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
import subprocess
import threading
import time
from typing import Any

from . import camera_net, cameras, files
from .nas_cameras import ANSWER_SECONDS, MAX_ANSWER, NasError, ask, connection, dial

logger = logging.getLogger(__name__)

ROUNDS = 100_000  # like phones.py
LOOK_SECONDS = 10
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
CAMERA = re.compile(r"[a-z][a-z0-9_]{0,30}")
STOPPED = "Its page says that it no longer runs the cameras"


def _save(link: dict[str, Any]) -> None:
    files.write_text(files.NAS_CAMERAS, json.dumps(link), 0o640)
    # The services without administrator rights read it.
    shutil.chown(files.NAS_CAMERAS, group="secure-home")


def pair_with(host: str, code: str, name: str, kind: str) -> dict[str, Any]:
    """Like a phone, with a code from the page. Neither side sends the code."""
    line, seen = dial(host, None, ANSWER_SECONDS)
    nonce = secrets.token_hex(16)
    plain = "".join(filter(str.isalnum, code)).upper()
    key = hashlib.pbkdf2_hmac("sha256", plain.encode(), nonce.encode(), ROUNDS)

    def proof(side: str) -> str:
        return hmac.new(key, f"{side}|{nonce}|{seen}".encode(), "sha256").hexdigest()

    question = {"name": name, "kind": kind, "nonce": nonce}
    try:
        line.request(
            "POST", "/v1/pair", json.dumps(question | {"proof": proof("phone")})
        )
        answer = line.getresponse()
        data = json.loads(answer.read(MAX_ANSWER))
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise NasError("The TrueNAS does not answer") from error
    finally:
        line.close()
    if not isinstance(data, dict) or answer.status != 200:
        reason = data.get("error") if isinstance(data, dict) else None
        raise NasError(str(reason or "The TrueNAS did not accept that")[:200])
    # Without this, anything at that address could say yes and get the password.
    if not hmac.compare_digest(proof("laptop"), str(data.get("proof", ""))):
        raise NasError("Something else than the Secure Home app answered there")
    return {"host": host, "fingerprint": seen, "token": str(data.get("token"))}


class Handover:
    """Connects to a TrueNAS, hands the cameras over, and keeps their list the same."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.problem: str | None = None

    def view(self) -> dict[str, Any]:
        link = connection()
        if not link:
            return {"host": None}
        return {
            "host": link["host"],
            "done": files.NAS_RUNS.exists(),
            "problem": self.problem,
        }

    def connect(self, body: dict[str, Any]) -> None:
        host, code = str(body.get("host", "")).strip(), str(body.get("code", ""))
        if not HOST.fullmatch(host):
            raise NasError("Enter the address of the TrueNAS, such as 192.168.1.20")
        settings = files.load_settings()
        if files.is_guest() or files.way_to_run(settings) != "lite":
            raise NasError("Stop using Frigate on this computer or the TrueNAS first")
        inside = [
            n for n, h in cameras.list_cameras().items() if camera_net.is_inside(h)
        ]
        if inside:
            raise NasError(
                f"The TrueNAS can't reach cameras on this laptop's own Wi-Fi. Connect "
                f"them to your router first: {', '.join(inside)}"
            )
        link = pair_with(host, code, "Secure Home laptop", "laptop")
        # Turns it on there. It has to download its program the first time.
        near = [*cameras.list_cameras().values(), host]
        ask(link, "/v1/station/start", {"near": near[:3]})
        with self._lock:
            self.problem = None
            _save(link)

    def disconnect(self, _body: dict[str, Any]) -> None:
        with self._lock:
            link, runs = connection(), files.NAS_RUNS.exists()
            if runs:
                try:
                    still_there = ask(link, "/v1/station")["on"] is not False
                except NasError:
                    still_there = True  # Two connections would be worse than none.
                if still_there:
                    cameras.replace({}, {})
            files.NAS_CAMERAS.unlink(missing_ok=True)
            files.NAS_RUNS.unlink(missing_ok=True)
            self.problem = None
            if runs:
                _restart()

    def run(self) -> None:
        while True:
            self.look()
            time.sleep(LOOK_SECONDS)

    def look(self) -> None:
        with self._lock:
            link = connection()
            if not link:
                return
            try:
                # A power cut in the middle of handing over leaves "done" out.
                if link.get("done") and files.NAS_RUNS.exists():
                    self._keep_list(link)
                else:
                    self._hand_over(link)
                self.problem = None
            except NasError as error:
                self.problem = str(error)
            except Exception:
                logger.exception("Could not hand the cameras over")
                self.problem = "That did not work. It is tried again"

    def _hand_over(self, link: dict[str, Any]) -> None:
        """All cameras or none. Until then, this laptop goes on recording."""
        state = ask(link, "/v1/station")
        if not state["on"]:
            raise NasError(STOPPED)
        if state["state"] != "ready":
            raise NasError(
                state["problem"] or "The TrueNAS is still getting its program"
            )
        there = ask(link, "/v1/station/cameras")["cameras"]
        hosts = {one["host"] for one in there.values()}
        chosen, added = cameras.qualities(), []
        password = cameras.saved_password() or ""
        # From here on, this laptop no longer connects to cameras.
        files.write_text(files.NAS_RUNS, "", 0o644)
        try:
            subprocess.run(["systemctl", "stop", cameras.collector()], check=True)
            for name, host in cameras.list_cameras().items():
                if host in hosts:
                    continue
                free = name if name not in there else f"{name[:28]}_2"
                camera = {"name": free, "host": host, "password": password}
                added.append(free)
                ask(link, "/v1/station/cameras/add", camera)
                if chosen.get(name, "full") != "full":
                    wanted = {"name": free, "quality": chosen[name]}
                    ask(link, "/v1/station/cameras/quality", wanted)
            _save(link | {"done": True})
            self._keep_list(link)
        except (NasError, OSError, subprocess.SubprocessError):
            for name in added:
                with contextlib.suppress(NasError):
                    ask(link, "/v1/station/cameras/remove", {"name": name})
            _save(link)
            files.NAS_RUNS.unlink(missing_ok=True)
            _restart()
            raise
        logger.info("The TrueNAS runs the cameras now")
        _restart()

    def _keep_list(self, link: dict[str, Any]) -> None:
        """The same cameras here as there, wherever somebody adds or removes one."""
        if not ask(link, "/v1/station")["on"]:
            raise NasError(STOPPED)
        there = ask(link, "/v1/station/cameras")["cameras"]
        hosts = {name: one["host"] for name, one in there.items()}
        if not all(CAMERA.fullmatch(name) for name in hosts):
            raise NasError("The TrueNAS sent something unreadable")
        qualities = {
            name: one["quality"]
            for name, one in there.items()
            if one["quality"] in cameras.QUALITIES
        }
        if cameras.replace(hosts, qualities):
            _restart()

    def change(self, what: str, body: dict[str, Any]) -> None:
        """Add, remove or change a camera there."""
        with self._lock:
            link = connection()
            ask(link, f"/v1/station/cameras/{what}", body)
            self._keep_list(link)


handover = Handover()


def _restart() -> None:
    subprocess.run(
        ["systemctl", "--no-block", "restart", cameras.collector()], check=True
    )
