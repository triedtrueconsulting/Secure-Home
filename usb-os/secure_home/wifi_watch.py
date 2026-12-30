"""Notice Wi-Fi devices near the adapter: python3 -m secure_home.wifi_watch

Listens only. It never transmits, joins a network or interferes with one.

- Enrolled devices, whose owners agreed to it, are shown by name.
- Any other device starts a "visit" in the log: when, how strong, and how many
  signals. Its address is not logged, so strangers cannot be identified or
  recognized on a later day.
- Attacks on the camera network, copies of it and jamming raise an alert at any
  hour. See wifi_protect and camera_watch.
"""

import ctypes
import json
import logging
import socket
import struct
import subprocess
import time
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

from . import camera_net, camera_watch, files, router_wifi
from .bluetooth_range import estimate
from .trail import Hours, Trail
from .wifi_frames import (
    KERNEL_FILTER,
    TYPICAL,
    Announcement,
    Disconnect,
    Sighting,
    distance,
    parse,
)
from .wifi_protect import EventLog, Events, Protect

try:
    # Added by the Bluetooth sensor: the silent switch and alerts to a phone
    from . import alerts, silent
except ImportError:
    alerts = silent = None

logger = logging.getLogger(__name__)

# 2.4 GHz channels that do not overlap. Searching phones visit all of them.
CHANNELS = (1, 6, 11)
CHANNEL_SECONDS = 3
# The camera network's channel gets a turn between all others, and longer ones.
OTHER_CHANNEL_SECONDS = 2
# Forget a device this long after its last signal.
NEARBY_SECONDS = 300
# One stray signal is not enough to raise an alert.
MIN_SIGNALS = 3
# Forget another network this long after its last announcement.
NETWORK_SECONDS = 300
MAX_NETWORKS = 500
HOURS_SECONDS = 600
# A visit ends after this long without an unknown device.
VISIT_GAP_SECONDS = 300
# Loading the adapter's program after it is plugged in
ADAPTER_START_SECONDS = 5
# The clock going back further than this is no small correction.
CLOCK_JUMP_SECONDS = 60
SO_ATTACH_FILTER = 26
SO_TIMESTAMPNS = 35
ETH_P_ALL = 3


def turns(home: int | None) -> list[tuple[int, int]]:
    """Channels to listen on, and for how many seconds."""
    if home is None:
        return [(channel, CHANNEL_SECONDS) for channel in CHANNELS]
    others = [channel for channel in CHANNELS if channel != home]
    return [
        turn
        for other in others
        for turn in ((home, CHANNEL_SECONDS), (other, OTHER_CHANNEL_SECONDS))
    ]


class Watch:
    """Keeps track of who is nearby. Holds no sockets, so it can be tested."""

    def __init__(self, min_signal: int, own_networks: set[str]) -> None:
        self.min_signal = min_signal
        self.own_networks = own_networks
        self.enrolled: dict[str, str] = {}
        # The owner's cameras, address to name
        self.cameras: dict[str, str] = {}
        self.nearby: dict[str, dict[str, Any]] = {}
        # How each signal changed, for the map
        self.trails: dict[str, Trail] = {}
        # Networks around here: the channel of each, and when it was last heard
        self._networks: dict[str, tuple[int, float]] = {}
        self.hours = Hours()
        self.visit: dict[str, Any] | None = None
        self._visit_devices: set[str] = set()
        self.last_unknown: float | None = None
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
            device = {
                "id": self._next_id,
                "first": now,
                "signals": 0,
                "own_wifi": False,
            }
            self.trails[sighting.device] = Trail()
            self._next_id += 1
            self.nearby[sighting.device] = device
        self.trails[sighting.device].add(now, sighting.signal)
        device["signals"] += 1
        device["signal"] = sighting.signal
        device["last"] = now
        device["own_wifi"] |= on_own_wifi

        if self.visit and sighting.device in self.enrolled:
            # Somebody who arrives just after their phone was heard as unknown
            self.visit["enrolled_nearby"] = self.enrolled_nearby()
        if self._recognized(sighting.device) or device["signals"] < MIN_SIGNALS:
            return False
        self._visit_devices.add(sighting.device)
        self.last_unknown = now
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

    def _recognized(self, address: str) -> bool:
        return (
            address in self.enrolled
            or address in self.cameras
            or self.nearby[address]["own_wifi"]
        )

    def hear_network(self, network: str, channel: int | None, now: float) -> None:
        """Count a network for its channel. Its address never leaves this program."""
        if channel and (
            network in self._networks or len(self._networks) < MAX_NETWORKS
        ):
            self._networks[network] = (channel, now)

    def networks(self) -> dict[int, int]:
        """How many networks of others there are on each channel."""
        return dict(
            Counter(
                channel
                for network, (channel, _) in self._networks.items()
                if network not in self.own_networks
            )
        )

    def shown(self, address: str, now: float) -> dict[str, Any]:
        """What the control center gets to know about a device in range."""
        device, trail = self.nearby[address], self.trails[address]
        level = trail.level(now)
        return device | {
            "address": address,
            "name": self.enrolled.get(address),
            "camera": self.cameras.get(address),
            "signal": level,
            "distance": distance(level),
            "estimate": estimate(level, TYPICAL),
            "trend": trail.trend(now),
            "trail": trail.shown(now),
            "seconds": round(now - device["first"]),
            "last": round(now - device["last"]),
        }

    def comes_closer(self, now: float) -> bool:
        """Whether an unknown device has just begun to come near, once for each visit."""
        if not self.visit or self.visit.get("closer"):
            return False
        for address in self._visit_devices & self.trails.keys():
            trail = self.trails[address]
            if trail.trend(now) == "closer" and distance(trail.level(now)) != "far":
                self.visit["closer"] = True
                return True
        return False

    def enrolled_nearby(self) -> list[str]:
        return sorted({self.enrolled[a] for a in self.nearby if a in self.enrolled})

    def tidy(self, now: float) -> dict[str, Any] | None:
        """Forget devices that left. Returns the visit if it has just ended."""
        for address, device in list(self.nearby.items()):
            if now - device["last"] > NEARBY_SECONDS:
                del self.nearby[address]
                del self.trails[address]
        self._networks = {
            network: (channel, last)
            for network, (channel, last) in self._networks.items()
            if now - last <= NETWORK_SECONDS
        }
        unknown = sum(not self._recognized(address) for address in self.nearby)
        self.hours.add(now, len(self.nearby), unknown)
        if self.visit and self.hours.unusual(now):
            self.visit["unusual"] = True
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
        try:
            files.write_json(self._path, visits)
        except OSError as error:
            # Listening and alerting matter more than the log.
            logger.warning("Could not save the visit: %s", error)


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


def access_point(info: str) -> tuple[str, int | None] | None:
    """Address and channel from "iw dev ... info", if that card makes a network."""
    words = info.split()
    if "AP" not in words:
        return None
    channel = int(words[words.index("channel") + 1]) if "channel" in words else None
    return words[words.index("addr") + 1].lower(), channel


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
        if "/usb" not in str(device) or name == router_wifi.interface():
            continue
        if run_iw("dev", name, "link").startswith("Connected"):
            continue
        driver = (interface / "device" / "driver").resolve().name
        candidates.append((driver not in camera_net.LISTENING_DRIVERS, name))
    return min(candidates)[1] if candidates else None


def replug(name: str) -> None:
    """Unplug and plug in the USB adapter by software.

    An adapter whose own program hangs does not recover from less. It loads that
    program again, and is back after a few seconds.
    """
    device = (Path("/sys/class/net") / name / "device").resolve()
    switch = device.parent / "authorized"
    switch.write_text("0")
    try:
        time.sleep(1)
    finally:
        switch.write_text("1")


def start_listening(name: str) -> socket.socket:
    # NetworkManager must let go first, or it would turn the adapter back.
    subprocess.run(["nmcli", "device", "set", name, "managed", "no"], check=False)
    subprocess.run(["ip", "link", "set", name, "down"], check=True)
    run_iw("dev", name, "set", "type", "monitor")
    subprocess.run(["ip", "link", "set", name, "up"], check=True)

    listener = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    attach_filter(listener)
    listener.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
    # Binding starts delivery, so nothing arrives before the filter is on.
    listener.bind((name, ETH_P_ALL))
    listener.settimeout(1)
    return listener


def receive(listener: socket.socket) -> tuple[bytes, float]:
    """The next frame and when the kernel got it, which stays right on a busy computer."""
    packet, extra, _flags, _sender = listener.recvmsg(512, 64)
    for level, kind, data in extra:
        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS:
            seconds, nanoseconds = struct.unpack("qq", data[:16])
            return packet, seconds + nanoseconds / 1e9
    return packet, time.time()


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
    files.wake(now)
    if alerts:
        alerts.send(
            "Unknown Wi-Fi device at night",
            f"{visit['distance'].capitalize()} from {visit['place']}. Check the cameras.",
        )


def raise_closer(visit: dict[str, Any], now: float) -> None:
    """A second alert, because this is no longer somebody who only passes by."""
    if silent and silent.get():
        return
    files.wake(now)
    if alerts:
        alerts.send(
            "Unknown Wi-Fi device is coming closer",
            f"Now {visit['distance']} from {visit['place']}. Check the cameras.",
        )


def publish(state: str, watch: Watch | None = None) -> None:
    """Tell the control center what is happening. Lives in memory only."""
    now: dict[str, Any] = {"state": state, "updated": time.time()}
    if watch:
        now["visit"] = watch.visit
        now["devices"] = [watch.shown(a, now["updated"]) for a in watch.nearby]
        now["hours"] = watch.hours.shown()
        now["normal"] = watch.hours.normal(now["updated"])
        now["networks"] = watch.networks()
    files.write_json(files.WIFI_NOW, now)


def save_hours(hours: Hours) -> None:
    try:
        files.write_text(files.WIFI_HOURS, json.dumps(hours.kept()))
    except OSError as error:
        logger.warning("Could not save the hours: %s", error)


class Guard:
    """Joins the protection of the camera network to files, alerts and the camera check."""

    def __init__(self, settings: dict[str, Any], now: float) -> None:
        self._settings = settings
        self.start_over(now)

    def start_over(self, now: float) -> None:
        """Forget everything. Also after the clock was set back, or nothing would be
        noticed until the times that are remembered have passed again."""
        wifi = self._settings["wifi"]
        self.log = EventLog(files.WIFI_EVENTS, wifi["keep_days"])
        self.log.close_left_open()
        self.events = Events(self._report)
        self.protect = Protect(self.events, wifi["min_signal"], now)
        self.cameras = camera_watch.CameraWatch(self.events, now)
        self._next_check = 0.0
        self._network_changed: int | None = None

    def check(self, now: float, watch: Watch | None = None) -> None:
        """Once a minute, with or without a listening adapter."""
        # It is never more than a minute ahead, unless the clock was set back.
        if self._next_check > now + 60 + CLOCK_JUMP_SECONDS:
            self.start_over(now)
        moved = camera_net.changed()
        if now < self._next_check <= now + 60 and moved == self._network_changed:
            return
        self._next_check = now + 60
        self._network_changed = moved
        wifi = self._settings["wifi"]
        network = camera_net.load() or {}
        own = own_networks()
        channel = None
        joined = None
        if network.get("kind") == "wifi":
            card = network["interface"]
            if (Path("/sys/class/net") / card).exists():
                made = access_point(run_iw("dev", card, "info"))
                if made:
                    own.add(made[0])
                    channel = made[1]
                    joined = camera_watch.joined(run_iw("dev", card, "station", "dump"))
        if watch:
            watch.own_networks = own
        self.protect.set_own(
            own | set(wifi["access_points"]),
            {network.get("name", ""), wifi["network"]},
            channel,
            confirmed=joined is not None or bool(wifi["access_points"]),
            routers=router_wifi.joined_networks(),
        )
        hardware = camera_watch.find_cameras()
        elsewhere, answered = (
            camera_watch.on_the_router() if hardware else (set(), set())
        )
        self.protect.cameras = {address: name for name, address in hardware.items()}
        if watch:
            watch.cameras = self.protect.cameras
        self.protect.tidy(now)
        self.cameras.check(
            hardware,
            dict.fromkeys(answered) | (joined or {}),
            now,
            network_down=network.get("kind") == "wifi" and joined is None,
            elsewhere=elsewhere,
            # By day, somebody unknown nearby is too common to mean much.
            unknown_nearby=watch.last_unknown
            if watch and files.is_night(self._settings, now)
            else None,
        )
        self.log.delete_old(now)

    def publish(self, listening: bool) -> None:
        files.write_json(
            files.PROTECTION_NOW,
            {
                "updated": time.time(),
                "state": self.protect.state if listening else "no adapter",
                "channel": self.protect.home,
                "unconfirmed": self.protect.unconfirmed(),
                "cameras": self.cameras.shown(),
            },
        )

    def _report(self, event: dict[str, Any], new: bool) -> None:
        shown = {key: value for key, value in event.items() if key != "alert"}
        shown["place"] = self._settings["wifi"]["place"]
        shown["night"] = files.is_night(self._settings, event["start"])
        if new:
            quiet = bool(silent and silent.get())
            event["outcome"] = "log"
            if event["alert"]:
                event["outcome"] = "silent" if quiet else "alert"
            logger.info("%s", event["title"])
        shown["outcome"] = event["outcome"]
        if new and event["outcome"] == "alert":
            files.wake(event["start"])
            if alerts:
                alerts.send(event["title"], event["detail"], urgent=True)
        self.log.save(shown)


def listen(name: str, settings: dict[str, Any], guard: Guard) -> None:
    watch = Watch(settings["wifi"]["min_signal"], own_networks())
    watch.hours = Hours(files.read_json(files.WIFI_HOURS, []))
    log = VisitLog(files.WIFI_LOG, settings["wifi"]["keep_days"])
    listener = start_listening(name)
    logger.info("Listening on %s", name)
    protect = guard.protect
    turn, channel, turn_started = 0, None, 0.0
    next_channel = next_minute = next_hours = 0.0
    while True:
        now = time.time()
        if turn_started > now + 1:  # the clock was set back
            if turn_started > now + CLOCK_JUMP_SECONDS:
                logger.info("The clock was set back, starting over")
                if watch.visit:
                    log.save(watch.visit)
                hours = watch.hours
                watch = Watch(settings["wifi"]["min_signal"], watch.own_networks)
                watch.hours = hours
                guard.start_over(now)
                protect = guard.protect
                channel = None
            next_channel = next_minute = next_hours = 0.0
            turn_started = now
        if now >= next_channel:
            if channel and protect.turn_ended(channel, now - turn_started, now):
                logger.info("Nothing from the camera network, restarting the adapter")
                listener.close()
                replug(name)
                return
            order = turns(protect.home)
            channel, seconds = order[turn % len(order)]
            turn += 1
            run_iw("dev", name, "set", "channel", str(channel))
            turn_started = time.time()
            next_channel = now + seconds
            watch.enrolled = files.read_json(files.DEVICES, {})
            if ended := watch.tidy(now):
                log.save(ended)
            if watch.comes_closer(now):
                log.save(watch.visit)
                logger.info("The unknown device is coming closer")
                if files.is_night(settings, now):
                    raise_closer(watch.visit, now)
            publish("listening", watch)
            guard.check(now, watch)
            guard.publish(listening=True)
        if now >= next_minute:
            log.delete_old(now)
            if watch.visit:
                log.save(watch.visit)
            next_minute = now + 60
        if now >= next_hours:
            save_hours(watch.hours)
            next_hours = now + HOURS_SECONDS
        try:
            packet, now = receive(listener)
        except TimeoutError:
            continue
        frame = parse(packet)
        if isinstance(frame, Announcement):
            protect.announcement(frame, now)
            watch.hear_network(frame.network, frame.channel, now)
            continue
        if isinstance(frame, Disconnect):
            protect.disconnect(frame, now)
            continue
        if frame is None:
            continue
        guard.cameras.heard(frame.device, frame.signal, now)
        new_visit = watch.see(frame, now)
        if frame.device in watch.nearby and frame.device in watch.enrolled:
            protect.person(watch.enrolled[frame.device], now)
        if new_visit:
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
    guard = Guard(settings, time.time())
    if not settings["wifi"]["enabled"]:
        log.delete_old(time.time())
        guard.log.delete_old(time.time())
        publish("off")
        files.PROTECTION_NOW.unlink(missing_ok=True)
        return
    while True:
        try:
            if name := find_adapter(settings["wifi"]["adapter"]):
                listen(name, settings, guard)
                time.sleep(ADAPTER_START_SECONDS)
                continue
            publish("no adapter")
        except (OSError, subprocess.CalledProcessError) as error:
            # Also happens when someone unplugs the adapter
            logger.warning("Wi-Fi watch stopped: %s", error)
            publish("no adapter")
        log.delete_old(time.time())
        try:
            guard.check(time.time())
        except OSError as error:
            logger.warning("Could not check the cameras: %s", error)
        guard.publish(listening=False)
        time.sleep(15)


if __name__ == "__main__":
    main()
