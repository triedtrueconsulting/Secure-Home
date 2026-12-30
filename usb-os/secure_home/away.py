"""Reaching this laptop from away, through the owner's own Tailscale network.

Tailscale joins the laptop and the phones into one private network, wherever they are.
It only passes on encrypted traffic between them, and nothing is opened to the internet.
On this network too, only the phone app's service answers.

It stays off until the owner turns it on, because it needs an account of theirs. The
Windows app doesn't use this: there Tailscale runs on Windows itself.
"""

import base64
import binascii
import fcntl
import json
import logging
import shutil
import socket
import struct
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import files

logger = logging.getLogger(__name__)

SERVICE = "secure-home-away"
# The service only starts while this is there.
CHOSEN = files.ETC / "away.json"
STATE = files.STATE.with_name("secure-home-away")
PROGRAM = "/usr/lib/secure-home/tailscale"
SOCKET = "/run/secure-home-away/tailscaled.sock"
INTERFACE = "tailscale0"
NAME = "secure-home"
SIOCGIFADDR = 0x8915

LOOK_SECONDS = 4
# Tailscale signs a device out after some months, unless the owner turns that off.
WARN_DAYS = 14


def address() -> str | None:
    """This computer's address in the owner's Tailscale network, while it is on."""
    request = struct.pack("256s", INTERFACE.encode())
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            answer = fcntl.ioctl(probe.fileno(), SIOCGIFADDR, request)
        except OSError:  # it is off, or not signed in
            return None
    return socket.inet_ntoa(answer[20:24])


def _ask(*words: str, seconds: float = 10) -> str:
    result = subprocess.run(
        [PROGRAM, f"--socket={SOCKET}", *words],
        capture_output=True,
        text=True,
        timeout=seconds,
    )
    if result.returncode:
        raise OSError(result.stderr.strip() or "Tailscale did not answer")
    return result.stdout


def _days_left(expiry: str | None, now: float) -> int | None:
    """Until the sign-in runs out. None if it never does."""
    if not expiry:
        return None
    try:
        return int((datetime.fromisoformat(expiry).timestamp() - now) // 86400)
    except ValueError:
        return None


class Away:
    """The System page's side of it. Runs in the control center, as administrator."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._signing_in: subprocess.Popen[str] | None = None
        self._link: dict[str, str] | None = None
        self._looked = -float(LOOK_SECONDS)
        self._seen: dict[str, Any] = {}

    def view(self) -> dict[str, Any]:
        if files.on_windows() or not Path(PROGRAM).exists():
            return {"state": "missing"}
        if not CHOSEN.exists():
            return {"state": "off"}
        with self._lock:
            if time.monotonic() - self._looked >= LOOK_SECONDS:
                self._seen = self._look()
                self._looked = time.monotonic()
            return self._seen

    def _look(self) -> dict[str, Any]:
        try:
            told = json.loads(_ask("status", "--json", "--peers=false"))
            state = told["BackendState"]
            me = told.get("Self") or {}
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return {"state": "starting"}
        chosen = files.read_json(CHOSEN, {})
        if state == "Running":
            self._link = None
            if not chosen.get("signed_in"):
                files.write_json(CHOSEN, chosen | {"signed_in": True})
            return {
                "state": "on",
                "address": next(
                    (one for one in told.get("TailscaleIPs") or () if "." in one), None
                ),
                "name": (me.get("DNSName") or "").rstrip("."),
                # False while there is no internet
                "online": bool(me.get("Online")),
                "days_left": _days_left(me.get("KeyExpiry"), time.time()),
            }
        if state == "NeedsMachineAuth":
            return {"state": "approve", "new": True}
        if state in ("NeedsLogin", "Stopped"):
            self._sign_in()
            # Being signed out later is a problem. The first time it isn't.
            new = not chosen.get("signed_in")
            return {"state": "sign_in", "new": new} | (self._link or {})
        return {"state": "starting"}

    def _sign_in(self) -> None:
        """Ask Tailscale for a link. The owner opens it on a phone to sign in there."""
        if self._signing_in and self._signing_in.poll() is None:
            return
        self._link = None
        # Only in the file by hand, for tests with a stand-in for Tailscale's own
        server = files.read_json(CHOSEN, {}).get("server")
        self._signing_in = subprocess.Popen(
            [PROGRAM, f"--socket={SOCKET}", "up", "--json", f"--hostname={NAME}"]
            # Only the phones' way in is wanted. Names, routes and firewall stay ours.
            + ["--accept-dns=false", "--accept-routes=false", "--netfilter-mode=off"]
            + ([f"--login-server={server}"] if server else []),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        threading.Thread(
            target=self._read_link, args=(self._signing_in,), daemon=True
        ).start()

    def _read_link(self, program: subprocess.Popen[str]) -> None:
        """It prints one object after another, each over several lines, and warnings."""
        text = ""
        for line in program.stdout or ():
            text = line if line.startswith("{") else text + line
            try:
                told = json.loads(text)
            except ValueError:
                continue
            text = ""
            if link := _link(told):
                self._link = link

    def start(self, _body: dict[str, Any]) -> None:
        if files.on_windows():
            raise ValueError("On a PC, install Tailscale in Windows instead")
        if not Path(PROGRAM).exists():
            raise ValueError("This version of Secure-Home doesn't have Tailscale")
        files.write_json(CHOSEN, {"since": time.time()})
        subprocess.run(["systemctl", "--no-block", "restart", SERVICE], check=True)

    def stop(self, _body: dict[str, Any]) -> None:
        """Sign out, and forget the account."""
        try:
            _ask("logout")
        except (OSError, subprocess.SubprocessError) as error:
            # Without internet the device stays in the owner's list of devices.
            logger.warning("Could not sign out of Tailscale: %s", error)
        CHOSEN.unlink(missing_ok=True)
        subprocess.run(["systemctl", "stop", SERVICE], check=True)
        with self._lock:
            if self._signing_in and self._signing_in.poll() is None:
                self._signing_in.terminate()
            self._signing_in = self._link = None
            self._looked = -float(LOOK_SECONDS)
        shutil.rmtree(STATE, ignore_errors=True)


def _link(told: Any) -> dict[str, str] | None:
    """The link to sign in with, and its picture, if they are what they should be."""
    if not isinstance(told, dict):
        return None
    url, picture = str(told.get("AuthURL", "")), str(told.get("QR", ""))
    if not url.startswith(("https://", "http://127.0.0.1")):
        return None
    head, _, data = picture.partition(",")
    try:
        good = head == "data:image/png;base64" and base64.b64decode(data, validate=True)
    except binascii.Error:
        good = False
    return {"url": url} | ({"picture": picture} if good else {})


away = Away()
