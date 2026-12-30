"""The map on the Nearby page: every device in range, by Wi-Fi and Bluetooth together.

Addresses stay on this side, as everywhere. A device gets a number for as long as it is
in range. What the page shows about unknown devices is not saved anywhere.
"""

import time
from typing import Any

from . import files, makers

try:
    # Added by the Bluetooth sensor
    from . import bluetooth_store
except ImportError:
    bluetooth_store = None

STALE_SECONDS = 180
SHOWN = (
    "signal", "distance", "estimate", "trend", "trail", "seconds", "last", "name", "type"
)  # fmt: skip


def view() -> dict[str, Any]:
    now = time.time()
    settings = files.load_settings()["wifi"]
    wifi = files.read_json(files.WIFI_NOW, {"state": "starting"})
    if now - wifi.get("updated", now) > STALE_SECONDS:
        wifi = {"state": "starting"}
    bluetooth, problem = _bluetooth(now)
    zones = bluetooth.get("zones", [])
    # The first one is this computer's own Bluetooth.
    own = zones[0]["name"] if zones else None
    learning = bluetooth.get("state") == "learning"
    devices = [_wifi(device) for device in wifi.get("devices", [])]
    for device in bluetooth.get("live", []):
        status = "known" if device["name"] else "learning" if learning else "unknown"
        devices.append(_blue(device, status, own))
    for device in bluetooth.get("equipment", []):
        devices.append(_blue(device, "equipment", own))
    return {
        "time": now,
        "devices": devices,
        # Phones that keep changing their address: how far each signal is right now
        "changing": [
            signal | {"place": _place(zone["name"], own)}
            for zone in zones
            for signal in zone.get("private", [])
        ],
        "places": [None, *(zone["name"] for zone in zones[1:])],
        "offline": [_place(z["name"], own) for z in zones if not z["online"]],
        "wifi": {
            "state": wifi["state"],
            "weakest": settings["min_signal"],
            "hours": wifi.get("hours", []),
            "networks": wifi.get("networks", {}),
            "channel": files.read_json(files.PROTECTION_NOW, {}).get("channel"),
        },
        "bluetooth": {
            "state": bluetooth.get("state", "stopped"),
            "problem": problem,
            "learned": bluetooth.get("learned", 0),
            "hours": bluetooth.get("hours", []),
        },
    }


def _bluetooth(now: float) -> tuple[dict[str, Any], str | None]:
    state = bluetooth_store.read_state() if bluetooth_store else {}
    if now - state.get("updated", 0) > STALE_SECONDS:
        return {}, None
    return state, state.get("problem")


def _place(zone: str, own: str | None) -> str | None:
    """None is this computer. Small sensors go by the name of their place."""
    return None if zone == own else zone


def _wifi(device: dict[str, Any]) -> dict[str, Any]:
    address = device["address"]
    made_up = makers.made_up(address)
    status = "known" if device["name"] else "yours" if device["own_wifi"] else "unknown"
    return {key: device.get(key) for key in SHOWN} | {
        "id": f"w{device['id']}",
        "number": device["id"],
        "kind": "wifi",
        "status": status,
        "place": None,
        "hides": made_up,
        "maker": None if made_up else makers.maker(address),
    }


def _blue(device: dict[str, Any], status: str, own: str | None) -> dict[str, Any]:
    return {key: device.get(key) for key in SHOWN} | {
        "id": f"b{device['id']}",
        "number": device["id"],
        "kind": "bluetooth",
        "status": status,
        "place": _place(device["zone"], own),
        "hides": False,
        "maker": makers.maker(device["address"]) if device.get("public") else None,
        "ends": None if device["name"] else device["address"][-5:],
    }
