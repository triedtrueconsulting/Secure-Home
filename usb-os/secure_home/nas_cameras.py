"""Lets a TrueNAS run the cameras, so that this laptop can be off.

A camera takes only one connection, so the TrueNAS and this laptop must never both use
one. After handing the cameras over, this laptop gets their clips, movement and live
video from the TrueNAS instead, so its own pages and sensors work with them as before.

The control center connects the two with handover.py. The service that talks to the
cameras otherwise, clips_only.py, runs serve().
"""

import contextlib
import hashlib
import hmac
import http.client
import json
import logging
import queue
import re
import shutil
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import files

logger = logging.getLogger(__name__)

PORT = 8790
CONNECT_SECONDS = 5
ANSWER_SECONDS = 60
CLIPS_SECONDS = 15
CHUNK = 64 * 1024
MAX_ANSWER = 2_000_000
MAX_CLIP_BYTES = 500_000_000
MAX_SOUND_BYTES = 2_000_000
CLIP = re.compile(r"\d+-\d+(?:[+-]\d+)?")


class NasError(ValueError):
    """The TrueNAS did not do it, with a reason to show."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.status = status


# The connection


def connection() -> dict[str, Any] | None:
    return files.read_json(files.NAS_CAMERAS, None)


def dial(
    host: str,
    fingerprint: str | None,
    timeout: float,
    connect_timeout: float = CONNECT_SECONDS,
) -> tuple[http.client.HTTPSConnection, str]:
    """Nothing is sent to a computer with another certificate than at the start."""
    encryption = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    encryption.minimum_version = ssl.TLSVersion.TLSv1_2
    # The TrueNAS makes its own certificate. This exact one is compared below.
    encryption.check_hostname = False
    encryption.verify_mode = ssl.CERT_NONE
    line = http.client.HTTPSConnection(
        host, PORT, timeout=connect_timeout, context=encryption
    )
    try:
        line.connect()
        line.sock.settimeout(timeout)
    except OSError as error:
        line.close()
        raise NasError(f"The TrueNAS does not answer at {host}") from error
    seen = hashlib.sha256(line.sock.getpeercert(True)).hexdigest()
    if fingerprint and not hmac.compare_digest(seen, fingerprint):
        line.close()
        raise NasError("Another computer answers at the address of the TrueNAS")
    return line, seen


@contextlib.contextmanager
def _open(
    link: dict[str, Any],
    method: str,
    path: str,
    body: bytes | None = None,
    kind: str = "application/json",
    timeout: float = ANSWER_SECONDS,
):
    line, _ = dial(link["host"], link["fingerprint"], timeout)
    headers = {"Authorization": f"Bearer {link['token']}", "Content-Type": kind}
    try:
        line.request(method, path, body, headers)
        answer = line.getresponse()
    except (OSError, http.client.HTTPException) as error:
        line.close()
        raise NasError("The TrueNAS does not answer") from error
    try:
        yield answer
    finally:
        answer.close()  # ends live video, so that the camera sleeps again
        line.close()


def ask(
    link: dict[str, Any],
    path: str,
    body: dict | None = None,
    timeout: float = ANSWER_SECONDS,
) -> dict[str, Any]:
    method, sent = ("GET", None) if body is None else ("POST", json.dumps(body))
    data = sent and sent.encode()
    with _open(link, method, path, data, timeout=timeout) as answer:
        try:
            data = json.loads(answer.read(MAX_ANSWER))
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise NasError("The TrueNAS sent something unreadable") from error
    if answer.status == 401:
        raise NasError(
            f"The TrueNAS no longer knows this {files.computer()}. Connect it again",
            401,
        )
    if answer.status != 200 or not isinstance(data, dict):
        reason = data.get("error") if isinstance(data, dict) else None
        reason = str(reason or "The TrueNAS has a problem")[:200]
        raise NasError(reason, answer.status)
    return data


# Alerts of this laptop's own sensors


class Forwarder:
    """Passes on what only this laptop noticed. The TrueNAS alerts for the cameras."""

    def __init__(self) -> None:
        self._waiting: queue.Queue[dict[str, Any]] = queue.Queue(50)
        threading.Thread(target=self._run, daemon=True).start()

    def add(self, alert: dict[str, Any]) -> None:
        if alert.get("camera") or not files.NAS_RUNS.exists():
            return
        with contextlib.suppress(queue.Full):
            self._waiting.put_nowait(alert)

    def _run(self) -> None:
        while True:
            alert = self._waiting.get()
            names = ("title", "text", "urgent", "quiet")
            body = {name: alert.get(name) for name in names}
            for pause in (2, 10, 0):
                try:
                    ask(connection() or {}, "/v1/station/alert", body)
                    break
                except (NasError, KeyError) as error:
                    logger.warning("The TrueNAS did not take an alert: %s", error)
                    time.sleep(pause)


# In the place of the service that talks to the cameras


class Relay(BaseHTTPRequestHandler):
    """What the bridge answers on this computer, from the one on the TrueNAS."""

    timeout = 30

    def do_GET(self) -> None:
        self._pass("GET", None)

    def do_DELETE(self) -> None:
        self._pass("DELETE", None)

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_SOUND_BYTES:
            self.send_error(413)
            return
        self._pass("POST", self.rfile.read(int(length)))

    def _pass(self, method: str, body: bytes | None) -> None:
        path, kind = f"/v1/station/bridge{self.path}", "audio/ogg"
        started = False
        try:
            link = connection()
            if not link:
                raise NasError("No TrueNAS is connected")
            # A sound or a question for movement takes up to a minute.
            with _open(link, method, path, body, kind, 100) as answer:
                self.send_response(answer.status)
                for name in ("Content-Type", "Content-Length"):
                    if value := answer.getheader(name):
                        self.send_header(name, value)
                self.end_headers()
                started = True
                while chunk := answer.read1(CHUNK):
                    self.wfile.write(chunk)
        except NasError as error:
            if not started:
                self.send_error(503, explain=str(error))
        except (OSError, http.client.HTTPException):
            pass  # the viewer left, or the TrueNAS did

    def log_message(self, format: str, *args: Any) -> None:
        pass


def fetch_clips(
    stores: dict[str, Any],
    most: int,
    days: int,
    link: dict[str, Any] | None = None,
    since: float = 0,
) -> None:
    """Get the clips that are missing here, the newest first."""
    from tapo_bridge.clips import Clip

    # A TrueNAS that only stands by shows this PC's clips at the usual place.
    place = "/v1/station/clips" if link else "/v1/clips"
    link = link or connection()
    if not link:
        return
    oldest_kept = max(time.time() - days * 86400, since)
    full: set[str] = set()
    for one in ask(link, "/v1/station/clips")["clips"]:
        camera, name = one["camera"], one["file"]
        store = stores.get(camera)
        if store is None or camera in full or not CLIP.fullmatch(name):
            continue
        clip = Clip.from_file(Path(f"{name}.mp4"))
        folders = (store.played, store.pending)
        if clip.end < oldest_kept or any(
            (folder / clip.filename).exists() for folder in folders
        ):
            continue
        saved = [Clip.from_file(path) for path in store.played.glob("*.mp4")]
        used = sum(path.stat().st_size for path in store.played.glob("*.mp4"))
        if used >= most * 0.9 and saved and clip < min(saved):
            full.add(camera)  # It would only be deleted again.
            continue
        fresh = store.incoming / f"nas-{clip.filename}"
        try:
            _download(link, f"{place}/{camera}/{name}.mp4", fresh)
            store.add(fresh, clip)
        finally:
            fresh.unlink(missing_ok=True)
        store.make_room(most)


def _download(link: dict[str, Any], path: str, target: Path) -> None:
    with _open(link, "GET", path) as answer:
        length = answer.getheader("Content-Length", "")
        if answer.status != 200 or not length.isdigit():
            raise NasError("The TrueNAS did not send a clip")
        if int(length) > MAX_CLIP_BYTES:
            raise NasError("The TrueNAS sent a clip that is too large")
        with target.open("wb") as file:
            shutil.copyfileobj(answer, file, CHUNK)
        if target.stat().st_size != int(length):
            raise NasError("A clip broke off")


def serve(
    port: int, stores: dict[str, Any], most: int, days: int, stopping: threading.Event
) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), Relay)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    said = None
    while not stopping.is_set():
        problem = None
        try:
            fetch_clips(stores, most, days)
        except (NasError, OSError, KeyError, TypeError) as error:
            problem = str(error)
        if problem and problem != said:
            logger.warning("No clips from the TrueNAS: %s", problem)
        said = problem
        for store in stores.values():
            store.delete_older_than(days)
        stopping.wait(CLIPS_SECONDS)
