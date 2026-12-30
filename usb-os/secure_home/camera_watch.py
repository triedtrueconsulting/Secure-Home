"""Notices when a camera goes quiet, and works out the likeliest reason.

Battery cameras sleep, so not transmitting is normal for them. A sleeping camera
still stays joined to its Wi-Fi network, which is what counts here. Only a camera
that is gone for longer than it ever is otherwise is called quiet, and that alone
never raises an alert.
"""

import json
import re
import subprocess
import urllib.request
from typing import Any

import yaml

from . import camera_net, files
from .wifi_protect import Events

BRIDGE_STATUS = "http://127.0.0.1:8710/status"

QUIET_SECONDS = 1800
# Something suspicious happened just before, so do not wait as long.
SUSPICIOUS_QUIET_SECONDS = 600
SUSPICIOUS_SECONDS = 600
MAX_QUIET_SECONDS = 6 * 3600
WEAK_DBM = -78
LOW_BATTERY = 15


def find_cameras() -> dict[str, str]:
    """Hardware address of each camera that is known by now."""
    try:
        saved = yaml.safe_load(files.TAPO_CONFIG.read_text()) or {}
    except FileNotFoundError:
        return {}
    known = {one["address"]: one["hardware"].lower() for one in camera_net.connected()}
    known = neighbors(_run("ip", "-4", "neigh")) | known
    hosts = {name: camera["host"] for name, camera in saved["cameras"].items()}
    return {name: known[host] for name, host in hosts.items() if host in known}


def neighbors(listing: str) -> dict[str, str]:
    """Network address to hardware address, from "ip neigh"."""
    found = re.findall(r"^(\S+) .*\blladdr (\S+)", listing, re.MULTILINE)
    return {address: hardware.lower() for address, hardware in found}


def outside(listing: str) -> set[str]:
    """Hardware addresses in "ip neigh" that don't use the network made here."""
    return {
        hardware
        for address, hardware in neighbors(listing).items()
        if not camera_net.is_inside(address)
    }


def on_the_router() -> tuple[set[str], set[str]]:
    """Devices on the owner's network, and those that answered just now."""
    known = ("ip", "-4", "neigh", "show")
    return outside(_run(*known)), outside(_run(*known, "nud", "reachable"))


def joined(station_dump: str) -> dict[str, int | None]:
    """Devices joined to this computer's network and their signal, from iw."""
    found: dict[str, int | None] = {}
    for part in re.split(r"^Station ", station_dump, flags=re.MULTILINE)[1:]:
        signal = re.search(r"^\s*signal:\s+(-\d+)", part, re.MULTILINE)
        found[part.split()[0].lower()] = int(signal[1]) if signal else None
    return found


def batteries() -> dict[str, int]:
    """Last known battery levels, from the Tapo bridge if it is running."""
    try:
        with urllib.request.urlopen(BRIDGE_STATUS, timeout=2) as response:
            status = json.load(response)
    except (OSError, ValueError):
        return {}
    return {
        name: camera["battery"]
        for name, camera in status.items()
        if isinstance(camera.get("battery"), int)
    }


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True).stdout


class CameraWatch:
    def __init__(self, events: Events, now: float) -> None:
        self._events = events
        self._started = now
        self._heard: dict[str, tuple[float, int | None]] = {}
        self._cameras: dict[str, dict[str, Any]] = {}
        self._addresses: set[str] = set()

    def heard(self, address: str, signal: int | None, now: float) -> None:
        """The listening adapter received something from this address."""
        if address in self._addresses:
            self._heard[address] = (now, signal)

    def check(
        self,
        cameras: dict[str, str],
        joined: dict[str, int | None] | None,
        now: float,
        network_down: bool = False,
        unknown_nearby: float | None = None,
        elsewhere: set[str] | None = None,
    ) -> None:
        """elsewhere: cameras that don't use the network this computer makes."""
        self._addresses = set(cameras.values())
        for name in set(self._cameras) - set(cameras):
            del self._cameras[name]
            self._events.end(f"camera {name}", now)
        if not cameras:
            return
        levels = batteries()
        for name, address in cameras.items():
            camera = self._cameras.setdefault(
                name,
                {
                    "last": None,
                    "signal": None,
                    "gap": 0.0,
                    "quiet": False,
                    "suspicion": None,
                },
            )
            down = network_down and address not in (elsewhere or ())
            camera["network_down"] = down
            camera["battery"] = levels.get(name, camera.get("battery"))
            last, signal = self._heard.get(address, (None, None))
            if joined and address in joined:
                last, signal = now, joined[address]
            if last and last > (camera["last"] or 0):
                if camera["last"] and not camera["quiet"]:
                    camera["gap"] = max(camera["gap"], last - camera["last"])
                camera["last"] = last
                camera["suspicion"] = None
                camera["signal"] = signal if signal is not None else camera["signal"]
            if down:
                # That says nothing about the camera, which needs time to rejoin.
                camera["last"] = camera["last"] and now
                continue
            self._judge(name, camera, now, unknown_nearby)

    def _judge(
        self, name: str, camera: dict, now: float, unknown_nearby: float | None
    ) -> None:
        last = camera["last"]
        if last is None:
            camera["quiet"] = now - self._started > QUIET_SECONDS
            return
        # Only what happened around the moment it was last heard counts.
        if now - last <= SUSPICIOUS_SECONDS and not camera["suspicion"]:
            camera["suspicion"] = self._suspicion(last, unknown_nearby)
        suspicion = camera["suspicion"]
        limit = SUSPICIOUS_QUIET_SECONDS if suspicion else QUIET_SECONDS
        limit = min(max(limit, 2 * camera["gap"]), MAX_QUIET_SECONDS)
        if now - last <= limit:
            if camera["quiet"]:
                camera["quiet"] = False
                self._events.end(f"camera {name}", last)
            return
        if camera["quiet"]:
            return
        camera["quiet"] = True
        low = camera["battery"] is not None and camera["battery"] <= LOW_BATTERY
        weak = camera["signal"] is not None and camera["signal"] <= WEAK_DBM
        if suspicion:
            reason = suspicion
        elif low:
            reason = f"Its battery was at {camera['battery']}%, so it is probably flat."
        elif weak:
            reason = "Its signal was already weak, so it may have lost the Wi-Fi."
        else:
            reason = "Battery and signal gave no warning, so go and look at it by day."
            if camera["battery"] is None:
                reason = "Its signal was fine. Check the battery in the Tapo app."
        camera["reason"] = reason
        self._events.start(
            f"camera {name}",
            now,
            "camera",
            # A flat battery explains it, whoever is around.
            alert=bool(suspicion) and not low,
            title=f"{name.replace('_', ' ').capitalize()} camera went quiet",
            detail=reason,
            camera=name,
            last_heard=last,
        )

    def _suspicion(self, last: float, unknown_nearby: float | None) -> str | None:
        since = last - SUSPICIOUS_SECONDS
        attacks = ("attack", "flood", "blocked")
        if any(self._events.ended_since(key, since) for key in attacks):
            return "It was cut off around the time of a Wi-Fi attack or blocked signal."
        if unknown_nearby and unknown_nearby >= since:
            return "An unknown device was near this computer around that time."
        return None

    def shown(self) -> list[dict[str, Any]]:
        """For the control center. Names only, no addresses."""
        found = []
        for name, camera in sorted(self._cameras.items()):
            state = "ok"
            if camera["network_down"]:
                state = "network down"
            elif camera["quiet"]:
                state = "quiet"
            elif camera["last"] is None:
                state = "waiting"
            elif camera["signal"] is not None and camera["signal"] <= WEAK_DBM:
                state = "weak"
            found.append(
                {
                    "name": name,
                    "state": state,
                    "last": camera["last"],
                    "battery": camera["battery"],
                    "reason": camera.get("reason") if state == "quiet" else None,
                }
            )
        return found
