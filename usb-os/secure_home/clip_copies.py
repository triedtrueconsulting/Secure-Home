"""Copies camera clips to a TrueNAS soon after they are saved, from any computer.

The receiver there, truenas/copies/receiver.py, only accepts new clips. What this
computer knows is enough to add one, and not to read, change or delete one, so the
copies are safe when this computer is stolen.

This part needs nothing but Python and works on Linux and Windows. Where the clips
are, and how to warn somebody, comes from whoever uses it: see copies.py.
"""

import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import ssl
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

PORT = 8791

LOOK_SECONDS = 3
# Asks the TrueNAS how it is, also when there is nothing to copy
HELLO_SECONDS = 600
RETRY_SECONDS = (5, 10, 20, 40, 60)
TIMEOUT_SECONDS = 30
# A restart of the TrueNAS or a short network fault is not worth an alert.
ALERT_SECONDS = 3600
# The status is written at least this often, so an older one means it stopped.
STATUS_SECONDS = 60
# While catching up, the list of copied clips is saved this often.
SAVE_SECONDS = 10

# The receiver uses the same.
ROUNDS = 100_000
CODE_LENGTH = 12


class CopyError(Exception):
    """Copying doesn't work now, with a reason to show."""


class ClipRefused(Exception):
    """The TrueNAS doesn't want this one clip. Others may still work."""


def proof(key: bytes, side: str, nonce: str, fingerprint: str) -> str:
    """Shows that a side knows the code, and which certificate it sees."""
    text = f"{side}|{nonce}|{fingerprint}"
    return hmac.new(key, text.encode(), "sha256").hexdigest()


class Line:
    """An encrypted connection to the receiver."""

    def __init__(self, host: str, port: int) -> None:
        encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        # The receiver makes its own certificate. It is compared with the one from
        # when the two were connected, which is stricter than the usual check.
        encryption.check_hostname = False
        encryption.verify_mode = ssl.CERT_NONE
        self._http = http.client.HTTPSConnection(
            host, port, timeout=TIMEOUT_SECONDS, context=encryption
        )
        try:
            self._http.connect()
        except OSError as error:
            raise CopyError(f"The TrueNAS doesn't answer at {host}") from error
        certificate = self._http.sock.getpeercert(binary_form=True)
        self.fingerprint = hashlib.sha256(certificate).hexdigest()

    def __enter__(self) -> "Line":
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def ask(
        self, method: str, path: str, body: Any = None, token: str = "", size: int = 0
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if size:
            headers["Content-Length"] = str(size)
        try:
            self._http.request(method, path, body, headers)
            response = self._http.getresponse()
            answer = json.loads(response.read())
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise CopyError("The connection to the TrueNAS broke off") from error
        if not isinstance(answer, dict):
            raise CopyError("The TrueNAS sent something unreadable")
        if response.status in (400, 409, 413):
            raise ClipRefused(answer.get("error"))
        if response.status == 401:
            raise CopyError(
                "The TrueNAS no longer knows this computer. Connect it again"
            )
        if response.status != 200:
            raise CopyError(str(answer.get("error") or "The TrueNAS has a problem"))
        return answer


def connect(address: str, code: str) -> dict[str, Any]:
    """Connect to the receiver, with the code from its log. Returns what to save.

    Raises ValueError, with a reason to show, when that doesn't work.
    """
    address = address.strip()
    found = re.fullmatch(
        r"([A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?)(?::(\d{1,5}))?", address
    )
    if not found or not 0 < int(found[2] or PORT) < 65536:
        raise ValueError("The address should look like 192.168.1.20")
    host, port = found[1], int(found[2] or PORT)
    code = "".join(filter(str.isalnum, code)).upper()
    if len(code) != CODE_LENGTH:
        raise ValueError(f"The code has {CODE_LENGTH} letters and numbers")
    nonce = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac("sha256", code.encode(), nonce.encode(), ROUNDS)
    try:
        with Line(host, port) as line:
            answer = line.ask(
                "POST",
                "/v1/pair",
                json.dumps(
                    {
                        "nonce": nonce,
                        "proof": proof(key, "sender", nonce, line.fingerprint),
                    }
                ),
            )
            wanted = proof(key, "truenas", nonce, line.fingerprint)
    except (CopyError, ClipRefused) as error:
        raise ValueError(str(error)) from error
    # Without this, anything at that address could say yes and collect the clips.
    if not hmac.compare_digest(wanted, str(answer.get("proof", ""))):
        raise ValueError("Something else than the clip copies app answered there")
    return {
        "host": host,
        "port": port,
        "fingerprint": line.fingerprint,
        "token": str(answer.get("token")),
        "since": time.time(),
    }


@dataclass(frozen=True)
class Clip:
    """A clip to copy. The times are in seconds since 1970."""

    path: Path
    camera: str
    start: int
    end: int
    # An incident's report, which has the incident's name in the camera's place
    report: bool = False


class Source(Protocol):
    """Where the clips are. An id stays the same for as long as the clip exists."""

    def ids(self) -> set[str]:
        """Every clip that is complete, whether it has been copied or not."""

    def find(self, clip: str) -> Clip | None:
        """None if it has just been deleted."""

    def newest(self, clips: set[str]) -> str:
        """The one that was recorded last."""

    def is_report(self, clip: str) -> bool:
        """Whether it is an incident's report. A newer one replaces it at any time."""


class Copier:
    """Copies what is in the source, and keeps trying when that doesn't work.

    remember is a file for the ids of copied clips. report gets the state whenever it
    changes, and at least every STATUS_SECONDS. tell warns the owner, with a title, a
    text and whether it is urgent enough for a sound. It returns False to be asked
    again later, such as at night.
    """

    def __init__(
        self,
        connection: dict[str, Any],
        source: Source,
        remember: Path,
        report: Callable[[dict[str, Any]], None],
        tell: Callable[[str, str, bool], bool],
    ) -> None:
        self._connection = connection
        self._source = source
        self._remember = remember
        self._send_report = report
        self._tell = tell
        try:
            saved = json.loads(remember.read_text())
        except (FileNotFoundError, ValueError):
            saved = {}
        # Another TrueNAS, or a new start of this one, has none of them yet. The
        # receiver says which it has, so asking about all of them costs little.
        same = saved.get("since") == connection["since"]
        self._copied: set[str] = set(saved["clips"]) if same else set()
        self._copied_at: float | None = saved.get("copied_at") if same else None
        self._missed: int = saved.get("missed", 0) if same else 0
        self._refused: set[str] = set()
        self._waiting: set[str] = set()
        self._there: dict[str, int] | None = None
        # Megabits a second of the last clip that was sent
        self._speed: float | None = None
        self._problem: str | None = None
        self._failing_since: float | None = None
        self._told = False
        self._failures = 0
        self._try_at = 0.0
        self._hello_at = 0.0
        self._written: tuple[float, dict[str, Any]] = (0.0, {})

    def run(self) -> None:
        while True:
            self.step(time.monotonic())
            time.sleep(LOOK_SECONDS)

    def step(self, now: float) -> None:
        """Look for clips, and copy what is waiting if it's time to try."""
        self._look()
        if now >= self._try_at and (self._waiting or now >= self._hello_at):
            if now >= self._hello_at:
                self._refused.clear()  # so that these are tried again
            try:
                self._copy_all()
            except ClipRefused:
                self._worked()  # the others are tried at the next look
            except CopyError as error:
                self._failed(str(error), now)
            else:
                self._worked()
                self._hello_at = now + HELLO_SECONDS
        self._alert(now)
        self._report()

    def _look(self) -> None:
        present = self._source.ids()
        gone = {c for c in self._waiting - present if not self._source.is_report(c)}
        if gone:
            logger.warning("%d clips were deleted before they were copied", len(gone))
            self._missed += len(gone)
        kept = self._copied & present
        if gone or kept != self._copied:
            self._copied = kept
            self._save()
        self._waiting = present - self._copied - self._refused
        if not self._takes_reports():
            self._waiting = {c for c in self._waiting if not self._source.is_report(c)}

    def _takes_reports(self) -> bool:
        """The app on the TrueNAS may be from before there were reports."""
        return "reports" in (self._there or {})

    def _copy_all(self) -> None:
        with Line(self._connection["host"], self._connection["port"]) as line:
            # The key only goes to the receiver that gave it.
            if line.fingerprint != self._connection["fingerprint"]:
                raise CopyError(
                    "Another computer, or a new installation, answers at that "
                    "address. Connect it again"
                )
            token = self._connection["token"]
            if self._waiting:
                try:
                    self._copy_waiting(line, token)
                finally:
                    self._save()
            self._there = line.ask("GET", "/v1/status", token=token)

    def _copy_waiting(self, line: Line, token: str) -> None:
        saved = time.monotonic()
        while self._waiting:
            # The newest first: after an outage it is the one that matters most.
            clip = self._source.newest(self._waiting)
            self._waiting.remove(clip)
            try:
                done = self._copy(line, clip, token)
            except ClipRefused as error:
                logger.warning("%s was refused: %s", clip, error)
                self._refused.add(clip)
                # The receiver hangs up after a refusal.
                raise
            except CopyError:
                self._waiting.add(clip)
                raise
            if done:
                self._copied.add(clip)
                self._copied_at = time.time()
            if time.monotonic() - saved >= SAVE_SECONDS:
                saved = time.monotonic()
                self._save()
            self._look()
            self._problem = None
            self._report()

    def _copy(self, line: Line, clip: str, token: str) -> bool:
        details = self._source.find(clip)
        try:
            file = details.path.open("rb") if details else None
        except FileNotFoundError:
            file = None
        except OSError as error:
            raise ClipRefused(f"it can't be read: {error}") from error
        if details is None or file is None:
            self._waiting.add(clip)  # the next look sorts it out
            self._look()
            return False
        with file:
            size = os.fstat(file.fileno()).st_size
            if not size:
                raise ClipRefused("it is empty")
            try:
                sha256 = hashlib.file_digest(file, "sha256").hexdigest()
            except OSError as error:
                raise ClipRefused(f"it can't be read: {error}") from error
            query = urllib.parse.urlencode(
                {
                    "camera": details.camera,
                    "start": details.start,
                    "end": details.end,
                    "offset": time.localtime(details.start).tm_gmtoff,
                    "size": size,
                    "sha256": sha256,
                }
            )
            address = f"/v1/{'report' if details.report else 'clip'}?{query}"
            if not line.ask("POST", address, token=token).get("have"):
                file.seek(0)
                started = time.monotonic()
                answer = line.ask("PUT", address, file, token, size)
                seconds = max(time.monotonic() - started, 0.001)
                self._speed = round(size * 8 / seconds / 1e6, 1)
                if not answer.get("have"):
                    raise CopyError("The TrueNAS sent something unreadable")
        return True

    def _save(self) -> None:
        saved = {
            "since": self._connection["since"],
            "copied_at": self._copied_at,
            "missed": self._missed,
            "clips": sorted(self._copied),
        }
        # In one step, so that a power cut never leaves half of it
        temporary = self._remember.with_suffix(".tmp")
        try:
            with temporary.open("w") as file:
                json.dump(saved, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self._remember)
        except OSError as error:
            # Copying goes on. After a restart, the receiver says what it has.
            logger.warning("Could not save which clips are copied: %s", error)

    def _failed(self, problem: str, now: float) -> None:
        if problem != self._problem:
            logger.warning("%s", problem)
        self._problem = problem
        if self._failing_since is None:
            self._failing_since = now
        wait = RETRY_SECONDS[min(self._failures, len(RETRY_SECONDS) - 1)]
        self._failures += 1
        self._try_at = now + wait

    def _worked(self) -> None:
        self._problem, self._failing_since, self._failures = None, None, 0

    def _alert(self, now: float) -> None:
        failing = self._failing_since
        if self._told and failing is None:
            text = "The TrueNAS has all of them."
            self._told = not self._tell("Clips are copied again", text, False)
        elif not self._told and failing is not None and now - failing >= ALERT_SECONDS:
            text = (
                f"{self._problem}. Clips waiting: {len(self._waiting)}. There is only "
                "one copy of them until this is fixed."
            )
            self._told = self._tell("Clips are not being copied", text, True)

    def _report(self) -> None:
        status = {
            "since": self._connection["since"],
            "problem": self._problem,
            "waiting": len(self._waiting),
            "copied_at": self._copied_at,
            "missed": self._missed,
            "refused": len(self._refused),
            "there": self._there,
            "reports": self._takes_reports() if self._there else None,
            "mbps": self._speed,
        }
        written, last = self._written
        now = time.time()
        if status == last and 0 <= now - written < STATUS_SECONDS:
            return
        self._send_report(status | {"time": now})
        self._written = (now, status)
