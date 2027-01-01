"""Incidents and the signals in them.

A signal belongs to an incident by time. Signals can arrive in any order and
minutes late, so one may join, start or connect incidents that already exist.

Unsaved incidents are deleted on a schedule. Saved ones are kept. There is no
place here for a device address. Only the owner links incidents, in a case, and
the only thing compared between incidents is a license plate. The same file holds the
log of plates, which has its own schedule.
"""

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import files
from .incidents_score import Score, Signal, score, title

FOLDER = Path("/var/lib/secure-home-incidents")

# A quiet spell this long ends an incident.
GAP_SECONDS = 10 * 60
# A busy day must not grow into one endless incident.
LONGEST_SECONDS = 4 * 3600
# Seen again after this long, a vehicle has come back and did not just stay.
VISIT_SECONDS = 3 * 3600
LEVELS = {"low": 0, "check": 1, "high": 2}

DEFAULTS: dict[str, Any] = {
    "keep_days": 7,
    # camera name: {"place": "Loading pen", "ignore": false}
    "cameras": {},
    # place name: {"guarded": true, "x": 0 to 100, "y": 0 to 100}
    "places": {},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start REAL NOT NULL,
    end REAL NOT NULL,
    score INTEGER NOT NULL DEFAULT 0,
    level TEXT NOT NULL DEFAULT 'low',
    night INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    reasons TEXT NOT NULL DEFAULT '[]',
    alerted INTEGER NOT NULL DEFAULT 0,
    seen INTEGER NOT NULL DEFAULT -1,
    saved INTEGER NOT NULL DEFAULT 0,
    name TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS signals (
    key TEXT PRIMARY KEY,
    incident INTEGER REFERENCES incidents (id),
    source TEXT NOT NULL,
    kind TEXT NOT NULL,
    start REAL NOT NULL,
    end REAL,
    camera TEXT,
    place TEXT NOT NULL,
    known TEXT,
    reported_start REAL,
    correction TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS signals_start ON signals (start);
CREATE INDEX IF NOT EXISTS signals_incident ON signals (incident);
CREATE TABLE IF NOT EXISTS evidence (
    incident INTEGER NOT NULL REFERENCES incidents (id),
    file TEXT NOT NULL,
    signal TEXT NOT NULL,
    origin TEXT NOT NULL,
    copied REAL,
    size INTEGER,
    sha256 TEXT,
    tries INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0,
    problem TEXT,
    PRIMARY KEY (incident, file)
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    plate TEXT NOT NULL DEFAULT '',
    look TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    losses TEXT NOT NULL DEFAULT '',
    police TEXT NOT NULL DEFAULT '',
    opened REAL NOT NULL,
    review REAL NOT NULL,
    closed REAL
);
CREATE TABLE IF NOT EXISTS case_incidents (
    case_id INTEGER NOT NULL REFERENCES cases (id),
    incident INTEGER NOT NULL REFERENCES incidents (id),
    -- Whether the incident is only saved because a case needs it
    kept_by_case INTEGER NOT NULL,
    PRIMARY KEY (case_id, incident)
);
-- One row for each vehicle whose plate was read. See plates.py and plates_view.py
CREATE TABLE IF NOT EXISTS sightings (
    event TEXT PRIMARY KEY,
    -- As the camera read it. Empty once the owner has deleted it
    reading TEXT NOT NULL,
    corrected TEXT,
    start REAL NOT NULL,
    end REAL,
    camera TEXT NOT NULL,
    score REAL,
    clip TEXT,
    video INTEGER NOT NULL DEFAULT 0,
    listed TEXT,
    correction TEXT,
    color TEXT,
    make TEXT,
    model TEXT,
    type TEXT,
    trailer TEXT,
    photo INTEGER NOT NULL DEFAULT 0,
    photo_tries INTEGER NOT NULL DEFAULT 0,
    photo_next REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS sightings_start ON sightings (start);
-- What the owner wrote about a plate
CREATE TABLE IF NOT EXISTS plates (
    plate TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    note TEXT NOT NULL,
    known INTEGER NOT NULL
);
-- Readings that the owner joined to a plate
CREATE TABLE IF NOT EXISTS plate_readings (
    reading TEXT PRIMARY KEY,
    plate TEXT NOT NULL
);
-- Plates that look alike but belong to different vehicles
CREATE TABLE IF NOT EXISTS plates_apart (
    one TEXT NOT NULL,
    other TEXT NOT NULL,
    PRIMARY KEY (one, other)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

SIGNAL_COLUMNS = (
    "key, source, kind, start, end, camera, place, known,"
    " reported_start, correction, data"
)


def settings() -> dict[str, Any]:
    everything = files.load_settings()
    found = DEFAULTS | everything.get("incidents", {})
    # Copying an entry here must not keep it longer than its own log would.
    limits = [found["keep_days"], everything["wifi"]["keep_days"]]
    limits.append(everything.get("bluetooth", {}).get("keep_days", 7))
    return found | {"kept_days": min(limits), "all": everything}


def place_of(settings: dict[str, Any], camera: str) -> str:
    chosen = settings["cameras"].get(camera, {}).get("place")
    return chosen or camera.replace("_", " ").capitalize()


def plain_plate(plate: str) -> str:
    """A plate without spaces and dashes, which are not always read."""
    return "".join(filter(str.isalnum, plate)).upper()


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self.database = sqlite3.connect(
            path or FOLDER / "incidents.db", timeout=10, isolation_level=None
        )
        self.database.row_factory = sqlite3.Row
        self.database.execute("PRAGMA secure_delete = ON")
        self.database.executescript(SCHEMA)

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.database.close()

    @contextmanager
    def changing(self) -> Iterator[None]:
        """Make several changes together, or none of them if something fails."""
        self.database.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.database.execute("COMMIT")
        except BaseException:
            # After some errors, such as a full drive, SQLite has already undone it.
            if self.database.in_transaction:
                self.database.execute("ROLLBACK")
            raise

    # Adding signals

    def add(self, signals: Iterable[Signal], now: float) -> set[int]:
        """Store new and changed signals. Returns the incidents they touched."""
        touched: set[int] = set()
        with self.changing():
            for signal in signals:
                touched |= self._add(signal, now)
            return {self._refresh(incident, now) for incident in touched} - {None}

    def _add(self, signal: Signal, now: float) -> set[int]:
        row = self.database.execute(
            f"SELECT incident, {SIGNAL_COLUMNS} FROM signals WHERE key = ?",
            (signal.key,),
        ).fetchone()
        before = _signal(row) if row else None
        # While something is still going on, only its first part changes an incident.
        settled = signal.end is not None or signal.reach(now) < now or not signal.opens
        if before == signal and settled:
            return set()
        old = row["incident"] if row else None
        self.database.execute(
            f"INSERT INTO signals ({SIGNAL_COLUMNS})"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (key) DO UPDATE SET source = excluded.source,"
            " kind = excluded.kind, start = excluded.start, end = excluded.end,"
            " camera = excluded.camera, place = excluded.place,"
            " known = excluded.known, reported_start = excluded.reported_start,"
            " correction = excluded.correction, data = excluded.data",
            (
                signal.key,
                signal.source,
                signal.kind,
                signal.start,
                signal.end,
                signal.camera,
                signal.place,
                signal.known,
                signal.reported_start,
                signal.correction,
                json.dumps(signal.data, sort_keys=True),
            ),
        )
        first, last = signal.start, signal.reach(now)
        if not signal.opens:
            touched = self._overlapping(signal.start, signal.end or now)
            if old and not self._is_last_in_saved(old, signal.key):
                self._move(signal.key, None)
            return touched | ({old} if old else set())

        moved = before is not None and abs(before.start - signal.start) > 1
        if old and (not moved or self._is_last_in_saved(old, signal.key)):
            return {old}
        if old:
            self._move(signal.key, None)
        near = self.database.execute(
            "SELECT id, start, end FROM incidents WHERE start <= ? AND end >= ?"
            " AND max(end, ?) - min(start, ?) <= ?"
            " ORDER BY saved DESC, id LIMIT 1",
            (last + GAP_SECONDS, first - GAP_SECONDS, last, first, LONGEST_SECONDS),
        ).fetchone()
        incident = (
            near["id"]
            if near
            else self.database.execute(
                "INSERT INTO incidents (start, end) VALUES (?, ?)", (first, last)
            ).lastrowid
        )
        self._move(signal.key, incident)
        # The next signal in this batch has to see the new length.
        self.database.execute(
            "UPDATE incidents SET start = min(start, ?), end = max(end, ?) WHERE id = ?",
            (first, last, incident),
        )
        return {incident} | ({old} if old else set())

    def _is_last_in_saved(self, incident: int, key: str) -> bool:
        """Whether a saved incident would be left empty without this signal."""
        return not self.database.execute(
            "SELECT 1 FROM signals WHERE incident = ? AND key != ?", (incident, key)
        ).fetchone() and bool(
            self.database.execute(
                "SELECT saved FROM incidents WHERE id = ?", (incident,)
            ).fetchone()["saved"]
        )

    def _move(self, key: str, incident: int | None) -> None:
        self.database.execute(
            "UPDATE signals SET incident = ? WHERE key = ?", (incident, key)
        )

    def _overlapping(self, first: float, last: float) -> set[int]:
        rows = self.database.execute(
            "SELECT id FROM incidents WHERE start <= ? AND end >= ?",
            (last + GAP_SECONDS, first - GAP_SECONDS),
        )
        return {row["id"] for row in rows}

    def _refresh(self, incident: int, now: float) -> int | None:
        """Work out an incident's length, neighbors and score again.

        Returns its number, which changes if it became part of another incident.
        """
        row = self.incident(incident)
        if row is None:  # joined to another one a moment ago
            return None
        own = self._members(incident)
        if not own:
            self.database.execute("DELETE FROM incidents WHERE id = ?", (incident,))
            return None
        start, end = min(s.start for s in own), max(s.reach(now) for s in own)
        self.database.execute(
            "UPDATE incidents SET start = ?, end = ? WHERE id = ?",
            (start, end, incident),
        )
        # A late signal can close the gap between two incidents.
        for other in self._overlapping(start, end) - {incident}:
            neighbor = self.incident(other)
            length = max(end, neighbor["end"]) - min(start, neighbor["start"])
            if length <= LONGEST_SECONDS and not (row["saved"] and neighbor["saved"]):
                keep, drop = sorted(
                    (row, neighbor), key=lambda i: (-i["saved"], i["id"])
                )
                self._join(keep, drop)
                return self._refresh(keep["id"], now)
        self._rate(incident, now)
        return incident

    def _join(self, keep: sqlite3.Row, drop: sqlite3.Row) -> None:
        self.database.execute(
            "UPDATE signals SET incident = ? WHERE incident = ?",
            (keep["id"], drop["id"]),
        )
        self.database.execute(
            "UPDATE incidents SET alerted = ?, seen = ? WHERE id = ?",
            (
                max(keep["alerted"], drop["alerted"]),
                min(keep["seen"], drop["seen"]),
                keep["id"],
            ),
        )
        self.database.execute("DELETE FROM incidents WHERE id = ?", (drop["id"],))

    def _rate(self, incident: int, now: float) -> None:
        chosen = settings()
        found = self.signals(incident, now)
        for signal in found:
            if signal.camera:
                signal.place = place_of(chosen, signal.camera)
        self._compare_plates(incident, found)
        guarded = {n for n, place in chosen["places"].items() if place.get("guarded")}
        result: Score = score(
            found, lambda t: files.is_night(chosen["all"], t), guarded, now
        )
        reasons = [vars(reason) for reason in result.reasons]
        self.database.execute(
            "UPDATE incidents SET score = ?, level = ?, night = ?, title = ?,"
            " reasons = ? WHERE id = ?",
            (
                result.points,
                result.level,
                result.night,
                title(found),
                json.dumps(reasons),
                incident,
            ),
        )

    def _compare_plates(self, incident: int, found: list[Signal]) -> None:
        """Note which vehicles are in an open case, or came here before."""
        read = [s for s in found if s.kind == "vehicle" and s.data.get("plate")]
        if not any(not s.known for s in read):
            return
        cases = self.database.execute(
            "SELECT plate, name FROM cases WHERE plate != '' AND closed IS NULL"
        )
        watched = {self.joined_plate(row["plate"]): row["name"] for row in cases}
        before = {
            plain_plate(s.data["plate"])
            for other, s in self.unfamiliar_vehicles()
            if other != incident and s.start < read[0].start - VISIT_SECONDS
        }
        for signal in read:
            plate = plain_plate(signal.data["plate"])
            signal.data["case"] = watched.get(plate)
            signal.data["repeat"] = plate in before

    # Reading

    def unfamiliar_vehicles(self) -> list[tuple[int, Signal]]:
        """Every vehicle with a plate that is not on the known list, by incident."""
        rows = self.database.execute(
            f"SELECT incident, {SIGNAL_COLUMNS} FROM signals WHERE kind = 'vehicle'"
            " AND known IS NULL AND incident IS NOT NULL"
            " AND ifnull(json_extract(data, '$.plate'), '') != ''"
        )
        return [(row["incident"], _signal(row)) for row in rows]

    def vehicles(self) -> list[Signal]:
        rows = self.database.execute(
            f"SELECT {SIGNAL_COLUMNS} FROM signals WHERE kind = 'vehicle'"
        )
        return [_signal(row) for row in rows]

    def joined_plate(self, plate: str) -> str:
        """The plate the owner joined this one to, or the plate itself."""
        plain = plain_plate(plate)
        row = self.database.execute(
            "SELECT plate FROM plate_readings WHERE reading = ?", (plain,)
        ).fetchone()
        return row["plate"] if row else plain

    def incident(self, incident: int) -> sqlite3.Row | None:
        return self.database.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident,)
        ).fetchone()

    def case(self, number: Any) -> tuple[sqlite3.Row, list[sqlite3.Row]]:
        """A case and its incidents, oldest first."""
        row = self.database.execute(
            "SELECT * FROM cases WHERE id = ?", (number,)
        ).fetchone()
        if row is None:
            raise ValueError("That case has been deleted")
        linked = self.database.execute(
            "SELECT incidents.* FROM incidents JOIN case_incidents"
            " ON incidents.id = incident WHERE case_id = ? ORDER BY start",
            (number,),
        ).fetchall()
        return row, linked

    def _members(self, incident: int) -> list[Signal]:
        rows = self.database.execute(
            f"SELECT {SIGNAL_COLUMNS} FROM signals WHERE incident = ?", (incident,)
        )
        return [_signal(row) for row in rows]

    def signals(self, incident: int, now: float) -> list[Signal]:
        """What belongs to an incident, and what else was noticed meanwhile."""
        row = self.incident(incident)
        beside = self.database.execute(
            f"SELECT {SIGNAL_COLUMNS} FROM signals WHERE incident IS NULL"
            " AND start <= ? AND ifnull(end, ?) >= ?",
            (row["end"] + GAP_SECONDS, now, row["start"] - GAP_SECONDS),
        )
        found = self._members(incident) + [_signal(r) for r in beside]
        return sorted(found, key=lambda s: s.start)

    def get(self, key: str, default: Any = None) -> Any:
        row = self.database.execute(
            "SELECT value FROM meta WHERE key = ?", (key,)
        ).fetchone()
        return json.loads(row["value"]) if row else default

    def put(self, key: str, value: Any) -> None:
        if self.get(key) != value:
            self.database.execute(
                "INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value))
            )

    # Upkeep

    def rate_all(self, now: float) -> None:
        """Score everything again, after the settings changed."""
        with self.changing():
            for row in self.database.execute("SELECT id FROM incidents").fetchall():
                self._rate(row["id"], now)

    def delete_old(self, now: float, days: float) -> None:
        """Delete everything past its time, except what is part of a saved incident."""
        limit = now - days * 86400
        with self.changing():
            old = "SELECT id FROM incidents WHERE saved = 0 AND end < ?"
            self.database.execute(
                f"DELETE FROM signals WHERE incident IN ({old})", (limit,)
            )
            self.database.execute(
                "DELETE FROM signals WHERE incident IS NULL AND ifnull(end, start) < ?"
                " AND NOT EXISTS (SELECT 1 FROM incidents WHERE saved = 1"
                " AND incidents.start - ? <= ifnull(signals.end, signals.start)"
                " AND incidents.end + ? >= signals.start)",
                (limit, GAP_SECONDS, GAP_SECONDS),
            )
            self.database.execute(
                "DELETE FROM incidents WHERE saved = 0 AND end < ?", (limit,)
            )


def _signal(row: sqlite3.Row) -> Signal:
    values = {name: row[name] for name in row.keys() if name != "incident"}  # noqa: SIM118
    return Signal(**values | {"data": json.loads(row["data"])})
