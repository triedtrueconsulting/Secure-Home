"""The map on the Nearby page: every device in range, by Wi-Fi and Bluetooth together.

Addresses stay on this side, as everywhere. A device gets a number for as long as it is
in range. What the page shows about unknown devices is not saved anywhere.
"""

import time
from typing import Any

from . import camera_net, files, insights, makers, watch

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
    joined = {one["hardware"].lower(): one["name"] for one in camera_net.connected()}
    devices = [_wifi(device, joined) for device in wifi.get("devices", [])]
    for device in bluetooth.get("live", []):
        status = "known" if device["name"] else "learning" if learning else "unknown"
        devices.append(_blue(device, status, own))
    for device in bluetooth.get("equipment", []):
        devices.append(_blue(device, "equipment", own))
    normal = {
        "wifi": wifi.get("normal") if wifi["state"] == "listening" else None,
        "bluetooth": bluetooth.get("normal") if not learning else None,
    }
    return {
        "time": now,
        "devices": devices,
        "insights": insights.conclusions(devices, normal, watch.clips(), now),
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


def _wifi(device: dict[str, Any], joined: dict[str, str]) -> dict[str, Any]:
    address = device["address"]
    made_up = makers.made_up(address)
    camera = device.get("camera")
    own = camera or device["own_wifi"]
    status = "known" if device["name"] else "yours" if own else "unknown"
    return {key: device.get(key) for key in SHOWN} | {
        "id": f"w{device['id']}",
        "number": device["id"],
        "kind": "wifi",
        "status": status,
        "place": None,
        "hides": made_up,
        "maker": None if made_up else makers.maker(address),
        "camera": camera,
        # What a device on the owner's own network calls itself there
        "host": joined.get(address) or None if own else None,
    }


def _blue(device: dict[str, Any], status: str, own: str | None) -> dict[str, Any]:
    return {key: device.get(key) for key in SHOWN} | {
        "id": f"b{device['id']}",
        "number": device["id"],
        "kind": "bluetooth",
        "status": status,
        "place": _place(device["zone"], own),
        "hides": False,
        **_maker(device),
        "ends": None if status == "known" else device["address"][-5:],
    }


def _maker(device: dict[str, Any]) -> dict[str, Any]:
    """An address that a maker gave out is better proof than what the device says."""
    maker = makers.maker(device["address"]) if device.get("public") else None
    said = None if maker else makers.company(device.get("company"))
    return {"maker": maker or said, "maker_said": bool(said)}
