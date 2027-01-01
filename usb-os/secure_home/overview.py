"""What the charts on the Watch page show, from every sensor at once."""

import json
import time
import urllib.request
from typing import Any

from . import copies, files, watch
from .live import BRIDGE

try:
    # Added by the Bluetooth sensor
    from . import bluetooth_store, bluetooth_view
except ImportError:
    bluetooth_store = bluetooth_view = None

HISTORY_SECONDS = 7 * 24 * 3600
# A week of events is a lot to ask Frigate for, and hardly changes in this time.
FRIGATE_SECONDS = 300
MAX_EVENTS = 5000
_from_frigate: dict[str, Any] = {"asked": 0.0, "times": []}


def _camera_times(mode: str, since: float) -> list[float]:
    if mode != "full":
        return [clip["start"] for clip in watch.clips() if clip["start"] >= since]
    if time.time() - _from_frigate["asked"] > FRIGATE_SECONDS:
        config = watch.ask_frigate("config")
        events = config and watch.visits(config, since, MAX_EVENTS)
        if events is not None:
            _from_frigate["asked"] = time.time()
            _from_frigate["times"] = [
                event["start_time"] for event in events if not event.get("sub_label")
            ]
    return [moment for moment in _from_frigate["times"] if moment >= since]


def _bluetooth_times(since: float) -> list[float]:
    if not bluetooth_store or not bluetooth_store.DATABASE.exists():
        return []
    database = bluetooth_store.connect()
    try:
        return [
            row["started"]
            for row in database.execute(
                "SELECT started FROM events WHERE started >= ?"
                " AND kind IN ('unknown', 'private')",
                (since,),
            )
        ]
    finally:
        database.close()


def _wifi_times(now: dict[str, Any], since: float) -> list[float]:
    visits = files.read_json(files.WIFI_LOG, [])
    starts = {visit["start"] for visit in (*visits, now.get("visit")) if visit}
    return [start for start in starts if start >= since]


def bridge_status() -> dict[str, dict[str, Any]] | None:
    """What the bridge knows about each Tapo camera, or None if it doesn't answer."""
    try:
        with urllib.request.urlopen(f"{BRIDGE}/status", timeout=2) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def camera_health() -> dict[str, dict[str, Any]]:
    """Battery and problems of each Tapo camera, as the bridge last saw them."""
    return {
        name: {
            "battery": camera.get("battery"),
            "failures": camera.get("failed_checks_in_a_row", 0),
            "online": camera.get("online"),
            "warnings": camera.get("warnings") or [],
            "recording": camera.get("recording"),
        }
        for name, camera in (bridge_status() or {}).items()
    }


def overview() -> dict[str, Any]:
    settings = files.load_settings()
    since = time.time() - HISTORY_SECONDS
    wifi = files.read_json(files.WIFI_NOW, {"state": "starting"})
    bluetooth = bluetooth_view.view() if bluetooth_view else None
    nearby = [
        {
            "kind": "wifi",
            "distance": device["distance"],
            "known": bool(device.get("name") or device["own_wifi"]),
        }
        for device in wifi.get("devices", [])
    ]
    if bluetooth:
        nearby += [
            {
                "kind": "bluetooth",
                "distance": device.get("distance"),
                "known": bool(device.get("name")),
            }
            for device in bluetooth.get("live", [])
        ]
    radios = not files.on_nas()  # A TrueNAS has no Wi-Fi or Bluetooth to listen with.
    return {
        # Only unknown visitors: when each one was first noticed
        "history": {
            "camera": sorted(_camera_times(settings["mode"], since)),
            "wifi": sorted(_wifi_times(wifi, since)) if radios else None,
            "bluetooth": sorted(_bluetooth_times(since))
            if bluetooth and radios
            else None,
        },
        "night": settings["night"],
        "nearby": nearby,
        "wifi": wifi["state"] if settings["wifi"]["enabled"] else "off",
        "bluetooth": bluetooth
        and {
            "state": bluetooth["state"],
            "problem": bluetooth.get("problem"),
            "learned": bluetooth.get("learned", 0),
        },
        "cameras": camera_health(),
        "copies": copies.view(),
    }
