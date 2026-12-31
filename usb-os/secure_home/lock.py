"""An optional PIN for changing things at the laptop's screen.

Watching stays open to anyone there, so the screen can hang on a wall. Without the PIN
nobody can turn alerts off, add a phone, remove a camera, delete anything or see the
Wi-Fi password. It protects against somebody at the screen, and not against somebody who
takes the drive out.

A forgotten PIN can be removed at the screen, but only a day later and with a phone alert
at once, so an intruder gains nothing by it.
"""

import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Any

from . import alerts, files

PIN = files.ETC / "lock.json"
ROUNDS = 300_000
# Stays open this long after the last change
OPEN_SECONDS = 600
MAX_ATTEMPTS = 5
WAIT_SECONDS = 300
FORGOTTEN_SECONDS = 24 * 3600

# Marking alerts as seen, and sounds, which are for scaring somebody off in a hurry
ALWAYS = re.compile(
    r"/api/(?:\w+/seen|sounds/(?:play|stop)|speaker/done|lock/(?:open|close|forgot))"
)


class Locked(Exception):
    """The PIN is needed first."""


class Lock:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._open_until = 0.0
        self._wrong = 0
        self._wait_until = 0.0

    def _saved(self) -> dict[str, Any]:
        saved = files.read_json(PIN, {})
        # Left out of view on Windows and the TrueNAS, which have a sign-in of their own.
        if not saved or files.is_guest():
            return {}
        # A clock that was set back starts the day again.
        asked = saved.get("forgotten")
        now = time.time()
        if asked and now < asked:
            files.write_json(PIN, saved | {"forgotten": now})
        elif asked and now - asked >= FORGOTTEN_SECONDS:
            PIN.unlink(missing_ok=True)
            return {}
        return saved

    def closed(self) -> bool:
        return bool(self._saved()) and time.monotonic() >= self._open_until

    def view(self) -> dict[str, Any]:
        saved = self._saved()
        asked = saved.get("forgotten")
        return {
            "set": bool(saved),
            "closed": self.closed(),
            "removed_at": asked + FORGOTTEN_SECONDS if asked else None,
        }

    def check(self, path: str) -> None:
        """Before every change. A change keeps the lock open for a while longer."""
        if ALWAYS.fullmatch(path):
            return
        if self.closed():
            raise Locked
        self._open_until = max(self._open_until, time.monotonic() + OPEN_SECONDS)

    def open(self, body: dict[str, Any]) -> None:
        with self._guard:  # one at a time, so guesses cannot overtake the count
            saved = self._saved()
            if not saved:
                return
            left = self._wait_until - time.monotonic()
            if left > 0:
                raise ValueError(
                    f"Too many wrong PINs. Wait {round(left / 60) or 1} min"
                )
            if not hmac.compare_digest(
                _digest(body.get("pin"), saved), saved["digest"]
            ):
                self._wrong += 1
                if self._wrong >= MAX_ATTEMPTS:
                    self._wrong = 0
                    self._wait_until = time.monotonic() + WAIT_SECONDS
                    alerts.send(
                        "Wrong PIN at the laptop",
                        f"Somebody entered {MAX_ATTEMPTS} wrong PINs at the screen.",
                        urgent=True,
                    )
                raise ValueError("That PIN is not right")
            self._wrong = 0
            self._open_until = time.monotonic() + OPEN_SECONDS
            if saved.pop("forgotten", None):
                files.write_json(PIN, saved)

    def close(self, _body: dict[str, Any]) -> None:
        self._open_until = 0.0

    def set(self, body: dict[str, Any]) -> None:
        """Choose or change the PIN, or remove it with an empty one."""
        if files.is_guest():
            raise ValueError(f"On a {files.computer()}, its own sign-in does this")
        pin = body.get("pin")
        if pin == "":
            PIN.unlink(missing_ok=True)
            return
        if not isinstance(pin, str) or not re.fullmatch(r"[0-9]{4,12}", pin):
            raise ValueError("Use 4 to 12 digits")
        saved = {"salt": secrets.token_hex(16)}
        files.write_json(PIN, saved | {"digest": _digest(pin, saved)})
        self._open_until = time.monotonic() + OPEN_SECONDS

    def forgot(self, _body: dict[str, Any]) -> None:
        saved = self._saved()
        if not saved or saved.get("forgotten"):
            return
        files.write_json(PIN, saved | {"forgotten": time.time()})
        alerts.send(
            "The PIN will be removed in 24 hours",
            "Somebody at the laptop's screen said it was forgotten."
            " If it wasn't you, enter the PIN there to stop this.",
            urgent=True,
        )


def _digest(pin: Any, saved: dict[str, Any]) -> str:
    salt = bytes.fromhex(saved["salt"])
    return hashlib.pbkdf2_hmac("sha256", str(pin).encode(), salt, ROUNDS).hex()


lock = Lock()
