"""Decides what each Bluetooth signal means, and where it was heard.

Devices with a fixed address are known, equipment, or unknown. Devices that
rotate their address are only ever counted. Their addresses are never compared
over time, so a phone cannot be followed from one address to the next.

A log entry holds one zone, where the signal was strongest. The zones a device
passed through are not recorded.
"""

import secrets
import statistics
from dataclasses import dataclass, field

from . import alerts, silent
from .bluetooth_hci import Report
from .bluetooth_phones import PREFIX, Recognizer
from .bluetooth_range import TYPICAL, distance, estimate, feet_text
from .bluetooth_store import fits, get_meta, set_meta
from .trail import Hours, Trail

CONFIRM_FIXED = 2  # windows before an unknown fixed device is reported
CONFIRM_PRIVATE = 3  # windows in a row with extra private devices
MOVED_SECONDS = 300
OFFLINE_SECONDS = 300
SAVE_SECONDS = 300
DAY = 86400
MAX_DEVICES = 500
STEADY_DB = 8
WALK_MINIMUM = 4  # windows that must hear the device in a walk test


@dataclass
class Presence:
    since: float
    since_wall: float
    last: float = 0
    rssi: int = -127
    zone: str = ""
    peak: int = -127
    peak_zone: str = ""
    windows: int = 0
    event: int | None = None
    owner: str | None = None  # the enrolled name the open entry belongs to
    token: str = field(default_factory=lambda: secrets.token_hex(8))
    trail: Trail = field(default_factory=Trail)
    closer: bool = False  # already noted for the open entry
    public: bool = False
    type: str | None = None
    company: int | None = None


@dataclass
class Equipment:
    last: float
    average: float | None = None
    shifted: float | None = None
    moved: int | None = None
    missing: int | None = None


@dataclass
class Zone:
    last: float
    count: int = 0
    private: list[Report] = field(default_factory=list)  # in the latest window
    extra_windows: int = 0
    event: int | None = None
    event_peak: int | None = None
    event_count: int = 0
    event_last: float = 0
    event_wall: float = 0
    offline: int | None = None


class Tracker:
    """Call window() after every listening window.

    `now` is a clock that never jumps, for durations. `wall` is the time of day.
    """

    def __init__(self, database, settings: dict, zones: list[str], now: float):
        self.database = database
        self.settings = settings
        self.zones = {name: Zone(last=now) for name in zones}
        self.present: dict[str, Presence] = {}
        self.equipment: dict[str, Equipment] = {}
        self.devices: dict[str, dict] = {}
        self.daytime: dict[int, tuple] = {}  # open entries that began by day
        self.last_window = now
        self.last_wall = 0.0
        self.last_event = 0
        self.unusual: set[int] = set()  # open entries that have this mark
        self.last_save = now
        self.version = None
        self.phones = Recognizer()
        self.hours = Hours(get_meta(database, "hours", None))
        self.walk: dict | None = None
        self.walk_signals: list[int] = []
        # A power cut leaves entries open, with no way to know when they ended.
        database.execute("UPDATE events SET ended = started WHERE ended IS NULL")
        self._load_learning()
        self._load_devices(now)

    # Reading what the control center changed

    def _load_learning(self) -> None:
        self.learned = get_meta(self.database, "learned_seconds", 0)
        self.learn_windows = get_meta(self.database, "learned_windows", {})
        self.learn_round = get_meta(self.database, "learn_round", 0)
        self.histograms = get_meta(self.database, "private_counts", {})
        self.samples = {
            (row["zone"], row["address"]): [row["seen"], row["total"], row["squares"]]
            for row in self.database.execute("SELECT * FROM learning")
        }

    @property
    def learning(self) -> bool:
        return self.learned < self.settings["learn_hours"] * 3600

    def _load_devices(self, now: float) -> None:
        # data_version changes only when another connection has written.
        version = self.database.execute("PRAGMA data_version").fetchone()[0]
        if not self.phones.refresh() and version == self.version:
            return
        self.version = version
        if get_meta(self.database, "learn_round", 0) != self.learn_round:
            self._load_learning()
        self._read_devices(now)

    def _read_devices(self, now: float) -> None:
        before = self.devices
        rows = self.database.execute("SELECT * FROM devices")
        self.devices = {row["address"]: dict(row) for row in rows}
        for phone, name in self.phones.names.items():
            self.devices[phone] = {"kind": "worker", "name": name}
        self.fits = fits(self.database)
        walk = get_meta(self.database, "walk", None)
        if walk != self.walk:
            self.walk, self.walk_signals = walk, []
        for address, device in self.devices.items():
            if device["kind"] == "equipment" and address not in self.equipment:
                self.equipment[address] = Equipment(last=now, average=device["rssi"])
        for address in list(self.equipment):
            if self._kind(address) != "equipment":
                item, zone = self.equipment.pop(address), before[address]["zone"]
                self._close(item.moved, None, zone, self.last_wall)
                self._close(item.missing, None, zone, self.last_wall)

    def _kind(self, address: str) -> str | None:
        device = self.devices.get(address)
        return device["kind"] if device else None

    # One listening window

    def window(self, heard: dict[str, list[Report]], now: float, wall: float) -> None:
        """`heard` has a key for every zone that was listening, even if quiet."""
        elapsed = min(now - self.last_window, 60)
        self.last_window, self.last_wall = now, wall
        self._load_devices(now)
        heard = self.phones.label(heard)
        self._watch_zones(heard, now, wall)
        self._watch_walk(heard, wall)
        self._watch_equipment(heard, now, wall)

        # Each device counts once, in the zone that heard it best.
        best: dict[str, tuple[Report, str]] = {}
        for zone, reports in heard.items():
            limit = self._min_rssi(zone)
            for report in reports:
                known = best.get(report.address)
                if report.rssi >= limit and (
                    known is None or report.rssi > known[0].rssi
                ):
                    best[report.address] = (report, zone)
        self._watch_fixed([b for b in best.values() if b[0].fixed], now, wall)
        for zone in heard:
            private = [r for r, z in best.values() if z == zone and not r.fixed]
            self.zones[zone].private = private
            signals = [report.rssi for report in private]
            self._watch_private(zone, signals, elapsed, now, wall)
        self._close_quiet_zones(now)
        if heard:
            changing = sum(zone.count for zone in self.zones.values())
            strangers = sum(address not in self.devices for address in self.present)
            self.hours.add(wall, len(self.present) + changing, strangers + changing)
            self._judge(now, wall)

        if self.learning and heard:
            self._learn(heard, elapsed, now)
        if self.daytime and self._loud_hours(wall):
            for event, details in list(self.daytime.items()):
                self._announce(event, *details)
            self.daytime = {}
        if now - self.last_save >= SAVE_SECONDS:
            self.save(now)

    def _judge(self, now: float, wall: float) -> None:
        """Note what makes an open entry about an unknown device more serious."""
        unknown = [
            presence
            for address, presence in self.present.items()
            if presence.event is not None and self._kind(address) is None
        ]
        if self.hours.unusual(wall):
            events = [presence.event for presence in unknown]
            events += [zone.event for zone in self.zones.values() if zone.event]
            for event in set(events) - self.unusual:
                self._mark(event, "unusual")
            self.unusual = set(events)
        for presence in unknown:
            if presence.closer or presence.trail.trend(now) != "closer":
                continue
            level = presence.trail.level(now)
            if distance(level, self.fits.get(presence.zone)) == "far":
                continue
            presence.closer = True
            self._mark(presence.event, "closer")
            if self._loud_hours(wall) and self._outcome() == "alert":
                self._notify("closer", level, presence.zone, None)

    def _mark(self, event: int, column: str) -> None:
        self.database.execute(f"UPDATE events SET {column} = 1 WHERE id = ?", (event,))

    def _min_rssi(self, zone: str) -> int:
        for sensor in self.settings["sensors"]:
            if sensor["zone"] == zone:
                return sensor.get("min_rssi", self.settings["min_rssi"])
        return self.settings["min_rssi"]

    def _watch_zones(self, heard, now: float, wall: float) -> None:
        for name, zone in self.zones.items():
            if name in heard:
                zone.last = now
                self._close(zone.offline, None, name, wall)
                zone.offline = None
            elif now - zone.last > OFFLINE_SECONDS and zone.offline is None:
                zone.offline = self._open("offline", wall, None, name)

    def _watch_fixed(self, best, now: float, wall: float) -> None:
        for report, zone in best:
            presence = self.present.get(report.address)
            if presence is None:
                if len(self.present) >= MAX_DEVICES:
                    continue
                presence = Presence(since=now, since_wall=wall)
                self.present[report.address] = presence
            presence.last = now
            presence.rssi = report.rssi
            if presence.zone != zone:
                presence.trail = Trail()  # two sensors can't be compared
            presence.trail.add(now, report.rssi)
            presence.public = report.public
            presence.type = report.type or presence.type
            presence.company = report.company or presence.company
            presence.zone = zone
            presence.windows += 1
            if report.rssi > presence.peak:
                presence.peak = report.rssi
                presence.peak_zone = zone
            self._log_presence(report.address, presence, wall)
        for address, presence in list(self.present.items()):
            away = now - presence.last
            if away > self.settings["gone_seconds"]:
                self._close(
                    presence.event, presence.peak, presence.peak_zone, wall - away
                )
                del self.present[address]

    def _log_presence(self, address: str, presence: Presence, wall: float) -> None:
        device = self.devices.get(address)
        owner = device["name"] if device else None
        if presence.event is not None and presence.owner != owner:
            # Enrolled or removed while in range.
            self._close(presence.event, presence.peak, presence.peak_zone, wall)
            presence.event = None
            presence.closer = False
            presence.since_wall = wall
        if presence.event is not None or self._kind(address) == "equipment":
            return
        if device:
            kind = "known"
        elif not self.learning and presence.windows >= CONFIRM_FIXED:
            kind = "unknown"
        else:
            return
        presence.owner = owner
        presence.event = self._open(
            kind, presence.since_wall, presence.peak, presence.peak_zone, owner
        )

    def _watch_private(self, name, signals, elapsed, now, wall) -> None:
        zone = self.zones[name]
        zone.count = len(signals)
        allowed = self.usual_private(name)
        for address, presence in self.present.items():
            if presence.zone == name and self._kind(address) == "worker":
                spare = self.settings["private_per_worker"]
                # An enrolled phone is already told apart from the others.
                allowed += max(0, spare - address.startswith(PREFIX))
        self._count_private(name, zone.count, elapsed)
        more = zone.count - allowed
        if self.learning or more <= 0:
            zone.extra_windows = 0
            return
        zone.extra_windows += 1
        # With other phones around, there is no telling which signal is the new
        # one, so no strength or distance is given.
        peak = max(signals) if allowed == 0 else None
        if zone.event is None:
            if zone.extra_windows < CONFIRM_PRIVATE:
                return
            zone.event = self._open("private", wall, peak, name, count=more)
            zone.event_peak = peak
            zone.event_count = more
        zone.event_last = now
        zone.event_wall = wall
        zone.event_count = max(zone.event_count, more)
        if peak is None or zone.event_peak is None:
            zone.event_peak = None
        else:
            zone.event_peak = max(zone.event_peak, peak)

    def _close_quiet_zones(self, now: float) -> None:
        for name, zone in self.zones.items():
            quiet = now - zone.event_last
            if zone.event is not None and quiet > self.settings["gone_seconds"]:
                self._close_private(name, zone)

    def _close_private(self, name: str, zone: Zone) -> None:
        self.database.execute(
            "UPDATE events SET count = ? WHERE id = ?", (zone.event_count, zone.event)
        )
        self._close(zone.event, zone.event_peak, name, zone.event_wall)
        zone.event = None

    def usual_private(self, zone: str) -> int:
        """The number of private devices that covers 95% of the time."""
        histogram = self.histograms.get(zone, [])
        total = sum(histogram)
        running = 0
        for count, seconds in enumerate(histogram):
            running += seconds
            if running >= total * 0.95:
                return count
        return 0

    def _count_private(self, zone: str, count: int, elapsed: float) -> None:
        count = min(count, 100)
        histogram = self.histograms.setdefault(zone, [])
        histogram += [0.0] * (count + 1 - len(histogram))
        histogram[count] += elapsed
        if sum(histogram) > 7 * DAY:  # let old habits fade
            self.histograms[zone] = [seconds / 2 for seconds in histogram]

    def _watch_equipment(self, heard, now: float, wall: float) -> None:
        signals = {
            zone: {report.address: report.rssi for report in reports}
            for zone, reports in heard.items()
        }
        for address, item in self.equipment.items():
            device = self.devices[address]
            zone, name = device["zone"], device["name"]
            if zone not in heard:
                item.last = now  # nobody was listening, so it isn't missing
                continue
            rssi = signals[zone].get(address)
            if rssi is None:
                away = now - item.last
                if away > self.settings["missing_minutes"] * 60 and not item.missing:
                    item.missing = self._open("missing", wall - away, None, zone, name)
                continue
            item.last = now
            self._close(item.missing, rssi, zone, wall)
            item.missing = None
            item.average = item.average * 0.9 + rssi * 0.1
            if abs(item.average - device["rssi"]) < self.settings["moved_db"]:
                item.shifted = None
                self._close(item.moved, rssi, zone, wall)
                item.moved = None
            elif item.shifted is None:
                item.shifted = now
            elif now - item.shifted >= MOVED_SECONDS and not item.moved:
                item.moved = self._open("moved", wall, rssi, zone, name)

    def _watch_walk(self, heard, wall: float) -> None:
        """Measure one enrolled device at a known distance from one sensor."""
        walk = self.walk
        if not walk or wall < walk["start"]:
            return
        if wall < walk["end"]:
            for report in heard.get(walk["zone"], []):
                if report.address == walk["address"]:
                    self.walk_signals.append(report.rssi)
            return
        signals, self.walk_signals, self.walk = self.walk_signals, [], None
        worked = len(signals) >= WALK_MINIMUM
        if worked:
            self.database.execute(
                "INSERT OR REPLACE INTO ranges VALUES (?, ?, ?)",
                (walk["zone"], walk["feet"], statistics.median(signals)),
            )
            self.fits = fits(self.database)
        result = {"zone": walk["zone"], "feet": walk["feet"], "worked": worked}
        set_meta(self.database, "walk_result", result)
        set_meta(self.database, "walk", None)

    # Learning what stays put

    def _learn(self, heard, elapsed: float, now: float) -> None:
        self.learned += elapsed
        for zone, reports in heard.items():
            self.learn_windows[zone] = self.learn_windows.get(zone, 0) + 1
            for report in reports:
                if not report.fixed or report.address in self.devices:
                    continue
                key = (zone, report.address)
                sample = self.samples.get(key)
                if sample is None:
                    if len(self.samples) >= MAX_DEVICES:
                        continue
                    sample = self.samples[key] = [0, 0.0, 0.0]
                sample[0] += 1
                sample[1] += report.rssi
                sample[2] += report.rssi**2
        if not self.learning:
            self._finish_learning(now)

    def _finish_learning(self, now: float) -> None:
        steady: dict[str, tuple[float, str]] = {}
        for (zone, address), (seen, total, squares) in self.samples.items():
            average = total / seen
            spread = max(0, squares / seen - average**2) ** 0.5
            if seen < self.learn_windows[zone] * 0.5 or spread > STEADY_DB:
                continue
            if address not in steady or average > steady[address][0]:
                steady[address] = (average, zone)
        for address, (average, zone) in steady.items():
            self.database.execute(
                "INSERT OR IGNORE INTO devices VALUES (?, 'equipment', ?, ?, ?)",
                (address, f"Stays put, ends {address[-5:]}", zone, average),
            )
        self.samples = {}
        self.save(now)
        self._read_devices(now)

    def save(self, now: float) -> None:
        """Keep learning progress through a restart, at one write per 5 minutes."""
        self.last_save = now
        self.database.execute("BEGIN IMMEDIATE")
        set_meta(self.database, "hours", self.hours.kept())
        # "Learn again" may have been pressed since this window began.
        if get_meta(self.database, "learn_round", 0) == self.learn_round:
            set_meta(self.database, "learned_seconds", self.learned)
            set_meta(self.database, "learned_windows", self.learn_windows)
            set_meta(self.database, "private_counts", self.histograms)
            self.database.execute("DELETE FROM learning")
            self.database.executemany(
                "INSERT INTO learning VALUES (?, ?, ?, ?, ?)",
                [(*key, *sample) for key, sample in self.samples.items()],
            )
        self.database.execute("COMMIT")

    # The log and alerts

    def _loud_hours(self, wall: float) -> bool:
        return self.settings["day_alerts"] or alerts.night(wall)

    def _open(self, kind, wall, peak, zone, name=None, count=1) -> int:
        unknown = kind in ("unknown", "private")
        by_day = unknown and not self._loud_hours(wall)
        outcome = "log" if kind == "known" or by_day else self._outcome()
        # Removing a person deletes entries. A number that was used before could still
        # belong to something that is going on.
        newest = self.database.execute("SELECT max(id) FROM events").fetchone()[0]
        self.last_event = event = max(self.last_event, newest or 0) + 1
        self.database.execute(
            "INSERT INTO events (id, kind, name, started, peak, zone, count, outcome)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (event, kind, name, wall, peak, zone, count, outcome),
        )
        if by_day:  # an alert if it is still here at night
            self.daytime[event] = (kind, peak, zone, name)
        if outcome == "alert":
            self._notify(kind, peak, zone, name)
        return event

    def _outcome(self) -> str:
        return "silent" if silent.get() else "alert"

    def _announce(self, event: int, *details) -> None:
        outcome = self._outcome()
        self.database.execute(
            "UPDATE events SET outcome = ? WHERE id = ?", (outcome, event)
        )
        if outcome == "alert":
            self._notify(*details)

    def _notify(self, kind, peak, zone, name) -> None:
        if kind == "missing":
            title, text = f"{name} is no longer heard", f"Last heard by: {zone}."
        elif kind == "moved":
            title, text = f"{name} may have moved", f"Heard by: {zone}."
        elif kind == "offline":
            title, text = f"Sensor offline: {zone}", "It may have lost power or Wi-Fi."
        else:
            title = f"Unknown Bluetooth device: {zone}"
            if kind == "closer":
                title = f"Unknown Bluetooth device is coming closer: {zone}"
            fitted = self.fits.get(zone)
            band = feet_text(peak, fitted) or distance(peak)
            text = f"Rough distance: {band}. " if band else ""
            text += "Check the cameras. Do not confront anyone."
        alerts.wake()
        alerts.send(title, text)

    def _close(self, event: int | None, peak, zone, wall: float) -> None:
        if event is not None:
            self.daytime.pop(event, None)
            self.database.execute(
                "UPDATE events SET ended = max(started, ?), peak = ?, zone = ?"
                " WHERE id = ?",
                (wall, peak, zone, event),
            )

    def stop(self, now: float, wall: float) -> None:
        for presence in self.present.values():
            ended = wall - (now - presence.last)
            self._close(presence.event, presence.peak, presence.peak_zone, ended)
        for address, item in self.equipment.items():
            zone = self.devices[address]["zone"]
            self._close(item.moved, None, zone, wall)
            self._close(item.missing, None, zone, wall)
        for name, zone in self.zones.items():
            self._close(zone.offline, None, name, wall)
            if zone.event is not None:
                self._close_private(name, zone)
        self.save(now)

    def _shown(self, address: str, presence: Presence, now: float) -> dict:
        device = self.devices.get(address)
        fitted = self.fits.get(presence.zone)
        level = presence.trail.level(now)
        return {
            "id": presence.token,
            "address": address,
            "name": device["name"] if device else None,
            "rssi": level,
            "distance": distance(level, fitted),
            "feet": feet_text(level, fitted),
            "zone": presence.zone,
            "seconds": round(now - presence.since),
            # For the map
            "signal": level,
            "estimate": estimate(level, fitted or TYPICAL),
            "trend": presence.trail.trend(now),
            "trail": presence.trail.shown(now),
            "last": round(now - presence.last),
            "public": presence.public,
            "type": presence.type,
            "company": presence.company,
        }

    def _shown_private(self, zone: str, report: Report) -> dict:
        """One signal from a device that hides its address. It gets no number."""
        fitted = self.fits.get(zone)
        return {
            "signal": report.rssi,
            "distance": distance(report.rssi, fitted),
            "estimate": estimate(report.rssi, fitted or TYPICAL),
            "type": report.type,
        }

    def state(self, now: float) -> dict:
        shown = {
            address: self._shown(address, presence, now)
            for address, presence in self.present.items()
        }
        equipment = {a for a in shown if self._kind(a) == "equipment"}
        hours = self.settings["learn_hours"]
        return {
            "state": "learning" if self.learning else "watching",
            "learned": min(1, self.learned / (hours * 3600)) if hours else 1,
            "live": [one for a, one in shown.items() if a not in equipment],
            "equipment": [one for a, one in shown.items() if a in equipment],
            "hours": self.hours.shown(),
            "normal": self.hours.normal(self.last_wall),
            "zones": [
                {
                    "name": name,
                    "online": zone.offline is None,
                    "private_now": zone.count,
                    "private_usual": self.usual_private(name),
                    "private": [self._shown_private(name, r) for r in zone.private],
                }
                for name, zone in self.zones.items()
            ],
        }
