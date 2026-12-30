"""Protects the camera network: notices attacks on it, copies of it, and jamming.

Also notes unknown hotspots and the arrival of enrolled people. It works on frames
that wifi_watch has received and never sends anything. It holds no sockets, so it
can be tested with made-up frames.

Addresses of other people's networks are kept in memory only, to tell a new hotspot
from a neighbor's router. They are never written down or reported.
"""

import logging
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import files
from .wifi_frames import Announcement, Disconnect, distance

logger = logging.getLogger(__name__)

BROADCAST = "ff:ff:ff:ff:ff:ff"

# A router disconnects a device once or twice now and then. Attack tools send
# several messages every second, because each only works for a moment.
ATTACK_MESSAGES = 10
ATTACK_SECONDS = 10
ATTACK_GAP_SECONDS = 120
# This many never-heard networks at once are made up.
FLOOD_NETWORKS = 40
FLOOD_SECONDS = 60
# The memory used stays small during a flood.
MAX_NETWORKS = 500

# Routers announce themselves this often.
ANNOUNCE_SECONDS = 0.1024
# How many turns on the camera network's channel it takes to know what is normal
BASELINE_TURNS = 20
# With fewer announcements than this in normal times, silence means nothing.
MIN_NORMAL = 0.3
BLOCKED_SHARE = 0.25
RESTART_AFTER_SECONDS = 30
BLOCKED_AFTER_SECONDS = 75
# A weaker but steady signal for this long is the new normal, such as a moved router.
RELEARN_AFTER_SECONDS = 3600

MIN_ANNOUNCEMENTS = 3
# Two transmitters behind one address take turns showing two different clocks.
CLOCK_TOLERANCE = 1_000_000
CLOCK_SWITCHES = 3
CLOCK_SECONDS = 60
MAX_CLOCKS = 4
# The camera network follows the router to another channel, and it takes a few seconds
# until that is known here.
MOVE_SECONDS = 10

GONE_SECONDS = 300
# Networks heard in the first minutes, or for hours on end, belong to the area.
LEARN_SECONDS = 600
SETTLED_SECONDS = 6 * 3600
FORGET_SETTLED_SECONDS = 12 * 3600
# Longer than a car takes to drive past
HOTSPOT_SECONDS = 20

# Phones go quiet for a while, so a short gap is not a new arrival.
AWAY_SECONDS = 4 * 3600
# The same thing starting again this soon is the same event, and does not alert twice.
REOPEN_SECONDS = 900

Report = Callable[[dict[str, Any], bool], None]


class Events:
    """Open events by kind. Tells "report" when one starts, changes or ends."""

    def __init__(self, report: Report) -> None:
        self._report = report
        self._last_id = 0
        self.open: dict[str, dict[str, Any]] = {}
        self._ended: dict[str, dict[str, Any]] = {}

    def start(
        self, key: str, now: float, kind: str, alert: bool, **details: Any
    ) -> None:
        """Start an event, or update its details if it is already open."""
        event = self.open.get(key)
        if event:
            if any(event.get(name) != value for name, value in details.items()):
                event.update(details)
                self._report(event, False)
            return
        ended = self._ended.pop(key, None)
        if ended and now - ended["end"] < REOPEN_SECONDS:
            self.open[key] = ended | details | {"end": None}
            self._report(self.open[key], False)
            return
        event = self._new(now, kind, alert, details) | {"end": None}
        self.open[key] = event
        self._report(event, True)

    def end(self, key: str, moment: float) -> None:
        if event := self.open.pop(key, None):
            event["end"] = moment
            self._ended[key] = event
            self._report(event, False)

    def once(self, now: float, kind: str, **details: Any) -> None:
        self._report(self._new(now, kind, False, details) | {"end": now}, True)

    def ended_since(self, key: str, moment: float) -> bool:
        """Whether an event was going on at any time after this moment."""
        ended = self._ended.get(key)
        return key in self.open or bool(ended and ended["end"] >= moment)

    def _new(self, now: float, kind: str, alert: bool, details: dict) -> dict[str, Any]:
        self._last_id = max(self._last_id + 1, int(now * 1000))
        event = {"id": self._last_id, "kind": kind, "start": now, "alert": alert}
        return event | {"distance": None} | details


class Protect:
    def __init__(self, events: Events, min_signal: int, now: float) -> None:
        self.events = events
        self.min_signal = min_signal
        self._started = now
        self.own: set[str] = set()
        self.names: set[str] = set()
        self._confirmed = False
        self.cameras: dict[str, str] = {}
        self._known_channel: int | None = None
        self._wrong_since = 0.0
        self._routers: set[str] = set()
        # Your transmitters that were heard: signal and channel
        self._own_heard: dict[str, tuple[int, int]] = {}

        self._disconnects: deque[float] = deque(maxlen=ATTACK_MESSAGES)
        self._targets: set[str] = set()
        self._last_attack = 0.0
        self._new_networks: deque[float] = deque(maxlen=FLOOD_NETWORKS)
        self._last_flood = 0.0

        self._networks: dict[str, dict[str, Any]] = {}
        self._copies: dict[str, dict[str, Any]] = {}
        self._clocks: dict[str, list[float]] = {}
        self._current_clock: dict[str, int] = {}
        self._switches: deque[float] = deque(maxlen=CLOCK_SWITCHES)
        self._wrong_channel = 0
        self._last_clone = 0.0
        self._last_hotspot = 0.0
        self._people: dict[str, float] = {}

        self._heard = 0
        self._usual: list[float] = []
        self.normal: float | None = None
        self._quiet_since: float | None = None
        self._restarted = False

    def set_own(
        self,
        own: set[str],
        names: set[str],
        channel: int | None,
        confirmed: bool,
        routers: set[str] | None = None,
    ) -> None:
        """Your transmitters and network names.

        channel: if this computer sets it.
        confirmed: the transmitters of the camera network itself are among "own".
        routers: those among "own" that this computer has joined.
        """
        if channel != self._known_channel:
            self._wrong_channel = 0
        # Without a camera network of its own, the router is the one to guard.
        self._routers = (routers or set()) if channel else set()
        self._confirmed = confirmed
        if own != self.own or channel != self._known_channel:
            self._forget_normal()
            self._own_heard = {a: h for a, h in self._own_heard.items() if a in own}
        self.own, self.names, self._known_channel = own, names - {""}, channel

    @property
    def home(self) -> int | None:
        """The camera network's channel."""
        if self._known_channel or not self._own_heard:
            return self._known_channel
        return max(self._own_heard.values())[1]

    @property
    def state(self) -> str:
        """Whether jamming could be noticed now."""
        if not self.own:
            return "no network"
        if self.normal is None:
            return "learning" if self._own_heard else "not heard"
        return "watching" if self.normal >= MIN_NORMAL else "weak"

    def unconfirmed(self) -> list[dict[str, Any]]:
        """Transmitters with the camera network's name that nobody has marked as yours."""
        return [
            {"address": address, "signal": copy["signal"], "channel": copy["channel"]}
            for address, copy in self._copies.items()
            if copy["count"] >= MIN_ANNOUNCEMENTS
        ]

    def disconnect(self, frame: Disconnect, now: float) -> None:
        if frame.repeated or frame.protected or self.own.isdisjoint(frame.addresses):
            return
        self._disconnects.append(now)
        for address in frame.addresses:
            if address in self.cameras:
                self._targets.add(self.cameras[address])
        full = len(self._disconnects) == ATTACK_MESSAGES
        if not full or now - self._disconnects[0] > ATTACK_SECONDS:
            return
        self._last_attack = now
        aimed = (
            f" Aimed at: {', '.join(sorted(self._targets))}." if self._targets else ""
        )
        self.events.start(
            "attack",
            now,
            "attack",
            alert=True,
            title="Wi-Fi attack on the cameras",
            detail="Many messages that throw devices off the camera network are being "
            f"sent. Cameras may be cut off.{aimed}",
        )

    def announcement(self, frame: Announcement, now: float) -> None:
        if frame.network in self._routers:
            return  # may be on any channel, and says nothing about the cameras' network
        if frame.network in self.own:
            self._own_announcement(frame, now)
        elif frame.name in self.names:
            self._copy(frame, now)
        else:
            self._other_network(frame, now)

    def _own_announcement(self, frame: Announcement, now: float) -> None:
        if self._known_channel and frame.channel not in (None, self._known_channel):
            self._wrong_channel += 1
            if self._wrong_channel == 1:
                self._wrong_since = now
            enough = self._wrong_channel >= MIN_ANNOUNCEMENTS
            if enough and now - self._wrong_since >= MOVE_SECONDS:
                self._clone(frame, now)
            return
        self._heard += 1
        if self._takes_turns(frame, now):
            self._clone(frame, now)
        elif (
            frame.channel
            and frame.signal is not None
            and "clone" not in self.events.open
        ):
            before = self.home
            self._own_heard[frame.network] = (frame.signal, frame.channel)
            if before and self.home != before:
                self._forget_normal()

    def _takes_turns(self, frame: Announcement, now: float) -> bool:
        started = frame.clock - now * 1e6
        clocks = self._clocks.setdefault(frame.network, [])
        for index, known in enumerate(clocks):
            if abs(known - started) < CLOCK_TOLERANCE:
                clocks[index] = started
                if self._current_clock[frame.network] != index:
                    self._current_clock[frame.network] = index
                    self._switches.append(now)
                break
        else:
            if len(clocks) == MAX_CLOCKS:
                clocks.clear()
            clocks.append(started)
            self._current_clock[frame.network] = len(clocks) - 1
        full = len(self._switches) == CLOCK_SWITCHES
        return full and now - self._switches[0] <= CLOCK_SECONDS

    def _clone(self, frame: Announcement, now: float) -> None:
        self._last_clone = now
        self.events.start(
            "clone",
            now,
            "fake_network",
            alert=True,
            title="A copy of the camera network",
            detail="Two transmitters are using the address of the camera network. One "
            "may be a copy made to trick the cameras.",
        )

    def _copy(self, frame: Announcement, now: float) -> None:
        if frame.signal is None:
            return
        copy = self._copies.get(frame.network)
        if copy is None:
            if len(self._copies) >= MAX_NETWORKS:
                return
            copy = {"count": 0, "signal": frame.signal}
            self._copies[frame.network] = copy
        copy["count"] += 1
        copy["signal"] = max(copy["signal"], frame.signal)
        copy["channel"] = frame.channel
        copy["last"] = now
        # Until one is marked as yours, there is nothing to compare with.
        if copy["count"] < MIN_ANNOUNCEMENTS or not self._confirmed:
            return
        password = "" if frame.has_password else " It has no password."
        self.events.start(
            "copy",
            now,
            "fake_network",
            alert=True,
            title="A copy of the camera network",
            detail="An unknown transmitter is using the camera network's name."
            f"{password} If it is a repeater or access point of yours, mark it on the "
            "Nearby page.",
            distance=distance(max(c["signal"] for c in self._copies.values())),
        )

    def _other_network(self, frame: Announcement, now: float) -> None:
        learning = now - self._started < LEARN_SECONDS
        network = self._networks.get(frame.network)
        if network is None:
            if not learning:
                self._count_new_network(now)
            if len(self._networks) >= MAX_NETWORKS:
                return
            network = {"first": now, "settled": learning, "strong": None}
            self._networks[frame.network] = network
        network["last"] = now
        network["settled"] |= now - network["first"] >= SETTLED_SECONDS
        if network["settled"] or frame.signal is None or frame.signal < self.min_signal:
            return
        network["strong"] = network["strong"] or now
        if now - network["strong"] < HOTSPOT_SECONDS or "flood" in self.events.open:
            return
        self._last_hotspot = now
        band = distance(frame.signal)
        order = ("far", "medium", "near")
        if event := self.events.open.get("hotspot"):
            band = max(band, event["distance"], key=order.index)
        self.events.start(
            "hotspot",
            now,
            "hotspot",
            alert=False,
            title="Unknown hotspot",
            detail="It can be a vehicle, a phone or a new router nearby.",
            distance=band,
        )

    def _count_new_network(self, now: float) -> None:
        self._new_networks.append(now)
        full = len(self._new_networks) == FLOOD_NETWORKS
        if full and now - self._new_networks[0] <= FLOOD_SECONDS:
            self._last_flood = now
            self.events.start(
                "flood",
                now,
                "attack",
                alert=True,
                title="Wi-Fi flooded with made-up networks",
                detail="Dozens of new networks appeared at once. Attack tools do this "
                "to confuse devices.",
            )

    def person(self, name: str, now: float) -> None:
        """An enrolled device was heard."""
        away = now - self._people.get(name, float("-inf"))
        self._people[name] = now
        # Right after the start nobody knows who was already here.
        if away > AWAY_SECONDS and now - self._started >= LEARN_SECONDS:
            self.events.once(
                now, "arrival", name=name, title=f"{name} arrived", detail=""
            )

    def turn_ended(self, channel: int, seconds: float, now: float) -> bool:
        """After listening on one channel. True if the adapter should be restarted."""
        heard, self._heard = self._heard, 0
        if channel != self.home or seconds <= 0:
            return False
        share = min(1.0, heard * ANNOUNCE_SECONDS / seconds)
        if self.normal is None or self.normal < MIN_NORMAL:
            self._usual.append(share)
            if len(self._usual) == BASELINE_TURNS:
                self.normal = sum(self._usual) / BASELINE_TURNS
                self._usual.clear()
            return False
        if share >= self.normal * BLOCKED_SHARE:
            self.normal += (share - self.normal) * 0.05
            self._quiet_since, self._restarted = None, False
            self.events.end("blocked", now)
            return False

        self._quiet_since = self._quiet_since or now
        quiet = now - self._quiet_since
        if share and quiet >= RELEARN_AFTER_SECONDS:
            self._forget_normal()
            self.events.end("blocked", now)
        elif quiet >= BLOCKED_AFTER_SECONDS:
            others = any(now - n["last"] < 60 for n in self._networks.values())
            self.events.start(
                "blocked",
                now,
                "blocked",
                alert=True,
                title="Camera network not heard",
                detail="Other Wi-Fi is still heard. The camera network may have lost "
                "power, or its channel is being jammed."
                if others
                else "No Wi-Fi is heard at all. It may be jammed, or the USB adapter "
                "has a fault.",
            )
        elif quiet >= RESTART_AFTER_SECONDS and not self._restarted:
            # Rules out an adapter that hangs, before raising an alarm
            self._restarted = True
            return True
        return False

    def _forget_normal(self) -> None:
        self._usual = []
        self.normal = None
        self._quiet_since, self._restarted = None, False

    def tidy(self, now: float) -> None:
        """Forget what is gone and end what has stopped."""
        for address, network in list(self._networks.items()):
            limit = FORGET_SETTLED_SECONDS if network["settled"] else GONE_SECONDS
            if now - network["last"] > limit:
                del self._networks[address]
        for address, copy in list(self._copies.items()):
            if now - copy["last"] > GONE_SECONDS or address in self.own:
                del self._copies[address]
        for key, last, gap in (
            ("attack", self._last_attack, ATTACK_GAP_SECONDS),
            ("flood", self._last_flood, ATTACK_GAP_SECONDS),
            ("clone", self._last_clone, GONE_SECONDS),
            ("hotspot", self._last_hotspot, GONE_SECONDS),
        ):
            if now - last > gap:
                self.events.end(key, last)
        if "copy" in self.events.open and not self.unconfirmed():
            self.events.end("copy", now)
        if self.home is None:
            self.events.end("blocked", now)
        if "attack" not in self.events.open:
            self._targets.clear()
        if "clone" not in self.events.open:
            self._wrong_channel = 0


class EventLog:
    """The list the control center and the incident timeline read."""

    def __init__(self, path: Path, keep_days: int) -> None:
        self._path = path
        self._keep = keep_days * 86400

    def save(self, event: dict[str, Any]) -> None:
        """Add an event, or update it if it is already there."""
        kept = [one for one in self._read() if one["id"] != event["id"]]
        kept.append(event)
        kept.sort(key=lambda one: one["id"])
        self._write(kept)

    def close_left_open(self) -> None:
        """End events that were going on when the computer or service stopped."""
        events = self._read()
        if any(event["end"] is None for event in events):
            stopped = self._path.stat().st_mtime
            for event in events:
                if event["end"] is None:
                    event["end"] = max(event["start"], stopped)
            self._write(events)

    def delete_old(self, now: float) -> None:
        events = self._read()
        kept = [e for e in events if (e["end"] or now) >= now - self._keep]
        if len(kept) != len(events):
            self._write(kept)

    def forget_person(self, name: str) -> None:
        events = self._read()
        kept = [event for event in events if event.get("name") != name]
        if len(kept) != len(events):
            self._write(kept)

    def _write(self, events: list[dict[str, Any]]) -> None:
        try:
            files.write_json(self._path, events)
        except OSError as error:
            # Listening and alerting matter more than the log.
            logger.warning("Could not save the event: %s", error)

    def _read(self) -> list[dict[str, Any]]:
        return files.read_json(self._path, [])
