"""Night hours, the screen wake-up and phone alerts, shared by every sensor.

Callers check silent.get() first. Nothing here is sent in silent mode.
"""

import json
import logging
import os
import threading
import time
import urllib.request
from pathlib import Path

SETTINGS = Path("/etc/secure-home/settings.json")
WAKE = Path("/run/secure-home/wake")
# Alerts for the Secure Home app. The phone service picks each file up at once.
APP = Path("/run/secure-home/alerts")
NIGHT = {"from": "20:00", "to": "06:00"}

log = logging.getLogger("alerts")


def _section(name: str) -> dict:
    try:
        section = json.loads(SETTINGS.read_text()).get(name)
    except (OSError, ValueError, AttributeError):
        section = None
    return section if isinstance(section, dict) else {}


def night(wall: float) -> bool:
    """Whether a time falls in the night hours, in the netbook's time zone."""
    hours = NIGHT | _section("night")
    clock = time.strftime("%H:%M", time.localtime(wall))
    start, end = hours["from"], hours["to"]
    if start <= end:
        return start <= clock < end
    return clock >= start or clock < end


def wake() -> None:
    """Ask the control center to turn the screen on and play the sound."""
    try:
        WAKE.write_text("bluetooth")
    except OSError as error:
        log.warning("Could not wake the screen: %s", error)


def send(
    title: str,
    text: str,
    urgent: bool = False,
    quiet: bool = False,
    camera: str | None = None,
) -> None:
    """Send a phone alert to the app, and to ntfy if an address is set.

    Never waits or raises. An urgent one is the loudest on the phone. A quiet one
    only appears in the list, without a sound. The app opens the camera, if one is
    given.
    """
    _to_app(
        {
            "title": title,
            "text": text,
            "urgent": urgent,
            "quiet": quiet,
            "camera": camera,
        }
    )
    url = _section("alerts").get("ntfy_url")
    if url:
        body = f"{title}\n{text}".encode()
        headers = {"Priority": "urgent"} if urgent else {}
        if quiet:
            headers = {"Priority": "low"}
        threading.Thread(target=_post, args=(url, body, headers), daemon=True).start()


def _to_app(alert: dict) -> None:
    path = APP / f"{time.time_ns()}-{os.getpid()}.json"
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(alert | {"time": time.time()}))
        # The sensors run as different users. The folder gives the file its group.
        temporary.chmod(0o640)
        temporary.replace(path)
    except OSError as error:
        log.warning("Alert not passed to the app: %s", error)


def _post(url: str, body: bytes, headers: dict) -> None:
    try:
        request = urllib.request.Request(url, data=body, headers=headers)
        urllib.request.urlopen(request, timeout=5).close()
    except (OSError, ValueError) as error:
        log.warning("Phone alert not sent: %s", error)
