"""Notice Wi-Fi devices near the adapter: python3 -m secure_home.wifi_watch

Listens only. It never transmits, joins a network or interferes with one.

- Enrolled devices, whose owners agreed to it, are shown by name.
- Any other device starts a "visit" in the log: when, how strong, and how many
  signals. Its address is not logged, so strangers cannot be identified or
  recognized on a later day.
"""

import ctypes
import json
import logging
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Any

from . import files
from .wifi_frames import KERNEL_FILTER, Sighting, parse

try:
    # Added by the Bluetooth sensor: the silent switch and alerts to a phone
    from . import alerts, silent
except ImportError:
    alerts = silent = None

logger = logging.getLogger(__name__)

# 2.4 GHz channels that do not overlap. Searching phones visit all of them.
CHANNELS = (1, 6, 11)
CHANNEL_SECONDS = 3
# Forget a device this long after its last signal.
NEARBY_SECONDS = 300
# One stray signal is not enough to raise an alert.
MIN_SIGNALS = 3
# A visit ends after this long without an unknown device.
VISIT_GAP_SECONDS = 300
# Rough on purpose: walls, pockets and phone models change the strength a lot.
NEAR_DBM = -55
MEDIUM_DBM = -70
SO_ATTACH_FILTER = 26
ETH_P_ALL = 3


def distance(signal: int) -> str:
    if signal >= NEAR_DBM:
        return "near"
    return "medium" if signal >= MEDIUM_DBM else "far"


class Watch:
    """Keeps track of who is nearby. Holds no sockets, so it can be tested."""

    def __init__(self, min_signal: int, own_networks: set[str]) -> None:
        self.min_signal = min_signal
        self.own_networks = own_networks
        self.enrolled: dict[str, str] = {}
        self.nearby: dict[str, dict[str, Any]] = {}
        self.visit: dict[str, Any] | None = None
        self._visit_devices: set[str] = set()
        self._next_id = 1

    def see(self, sighting: Sighting, now: float) -> bool:
        """Record a signal. Returns True if it starts a new visit."""
        if sighting.device in self.own_networks:
            return False  # this computer's own Wi-Fi card, looking for networks
        on_own_wifi = sighting.network in self.own_networks
        if sighting.network and not on_own_wifi:
            return False  # someone else's network, such as a neighbor's house
        if sighting.signal is None or sighting.signal < self.min_signal:
            return False

        device = self.nearby.get(sighting.device)
        if device is None:
            device = {"id": self._next_id, "signals": 0, "own_wifi": False}
            self._next_id += 1
            self.nearby[sighting.device] = device
        device["signals"] += 1
        device["signal"] = sighting.signal
        device["last"] = now
        device["own_wifi"] |= on_own_wifi

        known = sighting.device in self.enrolled or device["own_wifi"]
        if known or device["signals"] < MIN_SIGNALS:
            return False
        self._visit_devices.add(sighting.device)
        if self.visit:
            self.visit["end"] = now
            self.visit["strongest"] = max(self.visit["strongest"], sighting.signal)
            self.visit["distance"] = distance(self.visit["strongest"])
            self.visit["signals"] = len(self._visit_devices)
            return False
        self.visit = {
            "start": now,
            "end": now,
            "strongest": sighting.signal,
            "distance": distance(sighting.signal),
            "signals": 1,
            "enrolled_nearby": self.enrolled_nearby(),
        }
        return True

    def enrolled_nearby(self) -> list[str]:
        return sorted({self.enrolled[a] for a in self.nearby if a in self.enrolled})

    def tidy(self, now: float) -> dict[str, Any] | None:
        """Forget devices that left. Returns the visit if it has just ended."""
        for address, device in list(self.nearby.items()):
            if now - device["last"] > NEARBY_SECONDS:
                del self.nearby[address]
        if self.visit and now - self.visit["end"] > VISIT_GAP_SECONDS:
            ended, self.visit = self.visit, None
            self._visit_devices.clear()
            return ended
        return None


class VisitLog:
    def __init__(self, path: Path, keep_days: int) -> None:
        self._path = path
        self._keep = keep_days * 86400

    def save(self, visit: dict[str, Any]) -> None:
        """Add a visit, or update it if it is already the newest."""
        visits = files.read_json(self._path, [])
        if visits and visits[-1]["start"] == visit["start"]:
            visits.pop()
        self._write([*visits, visit])

    def delete_old(self, now: float) -> None:
        visits = files.read_json(self._path, [])
        kept = [visit for visit in visits if visit["end"] >= now - self._keep]
        if len(kept) != len(visits):
            self._write(kept)

    def _write(self, visits: list[dict[str, Any]]) -> None:
        files.write_json(self._path, visits)


def run_iw(*arguments: str) -> str:
    result = subprocess.run(["iw", *arguments], capture_output=True, text=True)
    if result.returncode:
        raise OSError(f"iw {' '.join(arguments)}: {result.stderr.strip()}")
    return result.stdout


def own_networks() -> set[str]:
    """This computer's Wi-Fi cards, and any Wi-Fi it is connected to."""
    found = set()
    for interface in Path("/sys/class/net").iterdir():
        if (interface / "phy80211").exists():
            found.add((interface / "address").read_text().strip())
            words = run_iw("dev", interface.name, "link").split()
            if words[:2] == ["Connected", "to"]:
                found.add(words[2].lower())
            info = run_iw("dev", interface.name, "info").split()
            if "AP" in info:
                found.add(info[info.index("addr") + 1].lower())
    return found


def find_adapter(wanted: str) -> str | None:
    """Pick the listening adapter: never the one that carries the network."""
    candidates = []
    for interface in sorted(Path("/sys/class/net").iterdir()):
        if not (interface / "phy80211").exists():
            continue
        name = interface.name
        if wanted != "auto":
            if name == wanted:
                return name
            continue
        device = (interface / "device").resolve()
        if "/usb" not in str(device):
            continue
        if run_iw("dev", name, "link").startswith("Connected"):
            continue
        driver = (interface / "device" / "driver").resolve().name
        candidates.append((driver != "rtl8187", name))
    return min(candidates)[1] if candidates else None


def start_listening(name: str) -> socket.socket:
    # NetworkManager must let go first, or it would turn the adapter back.
    subprocess.run(["nmcli", "device", "set", name, "managed", "no"], check=False)
    subprocess.run(["ip", "link", "set", name, "down"], check=True)
    run_iw("dev", name, "set", "type", "monitor")
    subprocess.run(["ip", "link", "set", name, "up"], check=True)

    listener = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    attach_filter(listener)
    # Binding starts delivery, so nothing arrives before the filter is on.
    listener.bind((name, ETH_P_ALL))
    listener.settimeout(1)
    return listener


def attach_filter(listener: socket.socket) -> None:
    program = ctypes.create_string_buffer(KERNEL_FILTER, len(KERNEL_FILTER))

    class Program(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ushort), ("steps", ctypes.c_void_p)]

    pointer = Program(len(KERNEL_FILTER) // 8, ctypes.addressof(program))
    listener.setsockopt(socket.SOL_SOCKET, SO_ATTACH_FILTER, bytes(pointer))


def mark_in_frigate(camera: str) -> bool:
    """Ask Frigate to save the camera's recording around this moment."""
    request = urllib.request.Request(
        f"http://127.0.0.1:5000/api/events/{camera}/unknown_device/create",
        data=json.dumps({"duration": 60, "include_recording": True}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5):
            return True
    except OSError as error:
        logger.warning("Could not mark the event in Frigate: %s", error)
        return False


def raise_alert(visit: dict[str, Any], now: float) -> None:
    if silent and silent.get():
        return
    files.WAKE.write_text(str(now))
    if alerts:
        alerts.send(
            "Unknown Wi-Fi device at night",
            f"{visit['distance'].capitalize()} from {visit['place']}. Check the cameras.",
        )


def publish(state: str, watch: Watch | None = None) -> None:
    """Tell the control center what is happening. Lives in memory only."""
    now: dict[str, Any] = {"state": state, "updated": time.time()}
    if watch:
        now["visit"] = watch.visit
        now["devices"] = [
            device
            | {
                "address": address,
                "name": watch.enrolled.get(address),
                "distance": distance(device["signal"]),
            }
            for address, device in watch.nearby.items()
        ]
    files.write_json(files.WIFI_NOW, now)


def listen(name: str, settings: dict[str, Any]) -> None:
    watch = Watch(settings["wifi"]["min_signal"], own_networks())
    log = VisitLog(files.WIFI_LOG, settings["wifi"]["keep_days"])
    listener = start_listening(name)
    logger.info("Listening on %s", name)
    channel = 0
    next_channel = next_minute = 0.0
    while True:
        now = time.time()
        if now >= next_channel:
            run_iw("dev", name, "set", "channel", str(CHANNELS[channel]))
            channel = (channel + 1) % len(CHANNELS)
            next_channel = now + CHANNEL_SECONDS
            watch.enrolled = files.read_json(files.DEVICES, {})
            if ended := watch.tidy(now):
                log.save(ended)
            publish("listening", watch)
        if now >= next_minute:
            watch.own_networks = own_networks()
            log.delete_old(now)
            if watch.visit:
                log.save(watch.visit)
            next_minute = now + 60
        try:
            packet = listener.recv(512)
        except TimeoutError:
            continue
        sighting = parse(packet)
        if sighting and watch.see(sighting, now):
            watch.visit["place"] = settings["wifi"]["place"]
            watch.visit["night"] = files.is_night(settings, now)
            if watch.visit["night"]:
                raise_alert(watch.visit, now)
            camera = settings["wifi"]["camera"]
            if settings["mode"] == "full" and camera:
                watch.visit["camera"] = camera
                watch.visit["recorded"] = mark_in_frigate(camera)
            log.save(watch.visit)
            publish("listening", watch)
            logger.info("Unknown device nearby")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = files.load_settings()
    log = VisitLog(files.WIFI_LOG, settings["wifi"]["keep_days"])
    if not settings["wifi"]["enabled"]:
        log.delete_old(time.time())
        publish("off")
        return
    while True:
        try:
            if name := find_adapter(settings["wifi"]["adapter"]):
                listen(name, settings)
            publish("no adapter")
        except (OSError, subprocess.CalledProcessError) as error:
            # Also happens when someone unplugs the adapter
            logger.warning("Wi-Fi watch stopped: %s", error)
            publish("no adapter")
        log.delete_old(time.time())
        time.sleep(15)


if __name__ == "__main__":
    main()
