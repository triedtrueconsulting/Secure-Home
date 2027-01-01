"""Lite mode: let Frigate on the TrueNAS read the plates and faces in the clips.

This computer is too slow for that. It turns each clip into a video for the TrueNAS, which
may ask for it on port 8710, and reads what Frigate found over an encrypted connection.
"""

import http.client
import json
import re
import sqlite3
import ssl
import subprocess
import urllib.error
from pathlib import Path
from typing import Any, BinaryIO

from . import cameras, files
from . import incidents_sources as sources
from .clip_reads import ClipReads
from .incidents_store import Store

PORT = 8971
PROXY = files.ETC / "screen.conf"
PROXY_PATTERN = Path(__file__).parent.parent / "screen.conf"
SERVICES = ["clips", "bridge", "screen", "incidents"]
ADDRESS = re.compile(r"[A-Za-z0-9.-]{1,253}(:\d{1,5})?")
PICTURE = re.compile(
    r"/frigate/api/(events/[\w.-]+/(?:thumbnail\.(?:webp|jpg)|face\.webp|clip\.mp4))"
)
TYPES = {"webp": "image/webp", "jpg": "image/jpeg", "mp4": "video/mp4"}

_frigate = sources.Frigate()
_reads = ClipReads()


def view() -> dict[str, Any]:
    settings = files.load_settings()
    if files.way_to_run(settings) != "helped":
        return {"server": None, "state": None, "cameras": []}
    try:
        with Store() as store:
            state = store.get("frigate", "starting")
            seen = store.get("cameras", [])
    except (sqlite3.Error, OSError):
        state, seen = "starting", []
    return {"server": settings["server"], "state": state, "cameras": seen}


def connect(body: dict[str, Any]) -> None:
    server, user, password = (body.get(name) for name in ("host", "user", "password"))
    if not isinstance(server, str) or not ADDRESS.fullmatch(server := server.strip()):
        raise ValueError("Enter the address of the TrueNAS, such as 192.168.1.20")
    if not all(isinstance(text, str) and text for text in (user, password)):
        raise ValueError("Enter the user name and password")
    settings = files.load_settings()
    if settings["mode"] != "lite" or files.is_guest():
        raise ValueError("This is only for Lite mode")
    if files.NAS_RUNS.exists():
        raise ValueError(
            "The TrueNAS runs the cameras, so this laptop has no part in it"
        )
    if ":" not in server:
        server = f"{server}:{PORT}"
    login = {"user": user, "password": password}
    _try(server, login)
    files.write_json(sources.LOGIN, login)
    files.write_text(PROXY, PROXY_PATTERN.read_text().replace("@SERVER@", server))
    files.save_settings(settings | {"server": server})
    _restart()


def _try(server: str, login: dict[str, str]) -> None:
    # Frigate makes its own certificate, as in rootfs/usr/lib/secure-home/screen.conf.
    unchecked = ssl.create_default_context()
    unchecked.check_hostname = False
    unchecked.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(server, timeout=10, context=unchecked)
    try:
        headers = {"Content-Type": "application/json"}
        connection.request("POST", "/api/login", json.dumps(login), headers)
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException):
        raise ValueError(
            "No answer from Frigate there. Check the address and that the app runs"
        ) from None
    finally:
        connection.close()
    if status == 401:
        raise ValueError("Frigate did not accept that user name and password")
    if status != 200:
        raise ValueError("That is not Frigate, or it is still starting")


def disconnect(_: dict[str, Any]) -> None:
    settings = files.load_settings()
    if files.way_to_run(settings) != "helped":
        return
    files.save_settings(settings | {"server": ""})
    sources.LOGIN.unlink(missing_ok=True)
    _restart()


def _restart() -> None:
    cameras.rewrite()
    # Each one starts only if it belongs to the new way to run.
    names = [f"secure-home-{name}" for name in SERVICES]
    subprocess.run(["systemctl", "--no-block", "restart", *names], check=True)


def picture(path: str) -> tuple[BinaryIO, str] | None:
    """What Frigate has under a page address, or None."""
    found = PICTURE.fullmatch(path)
    if not found:
        return None
    if files.way_to_run(files.load_settings()) == "helped":
        source = _frigate
    elif files.reads_clips():
        source = _reads
    else:
        return None
    try:
        answer = source.open(found[1])
    except (OSError, urllib.error.URLError):
        return None
    if source is _reads:
        return answer, answer.headers.get_content_type()
    return answer, TYPES[path.rpartition(".")[2]]
