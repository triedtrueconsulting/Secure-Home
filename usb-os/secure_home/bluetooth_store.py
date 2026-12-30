"""The Bluetooth sensor's settings, database and live state file.

Addresses are stored only for enrolled devices, for equipment that belongs here,
and briefly while learning what belongs here. The log never holds an address.
"""

import json
import os
import sqlite3
from pathlib import Path

from .bluetooth_range import Fit, fit

DATABASE = Path("/var/lib/secure-home-bluetooth/bluetooth.db")
STATE = Path("/run/secure-home-bluetooth/state.json")
SETTINGS = Path("/etc/secure-home/settings.json")

DEFAULTS = {
    "adapter": 0,
    "window_seconds": 5,
    "duty": 0.5,
    "min_rssi": -88,
    "learn_hours": 24,
    "keep_days": 7,
    "gone_seconds": 300,
    "missing_minutes": 30,
    "moved_db": 15,
    "private_per_worker": 2,
    "day_alerts": False,
    "frigate_url": "http://127.0.0.1:5000",
    "zone": "Netbook",
    "sensors": [],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    address TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('worker', 'equipment')),
    name TEXT NOT NULL,
    zone TEXT,
    rssi REAL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT,
    started REAL NOT NULL,
    ended REAL,
    peak INTEGER,
    zone TEXT,
    count INTEGER NOT NULL DEFAULT 1,
    outcome TEXT NOT NULL CHECK (outcome IN ('alert', 'silent', 'log')),
    dismissed INTEGER NOT NULL DEFAULT 0,
    camera_checked INTEGER NOT NULL DEFAULT 0,
    camera TEXT,
    camera_event TEXT,
    incident TEXT,
    closer INTEGER NOT NULL DEFAULT 0,
    unusual INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_started ON events (started);
CREATE TABLE IF NOT EXISTS learning (
    zone TEXT NOT NULL,
    address TEXT NOT NULL,
    seen INTEGER NOT NULL,
    total REAL NOT NULL,
    squares REAL NOT NULL,
    PRIMARY KEY (zone, address)
);
CREATE TABLE IF NOT EXISTS ranges (
    zone TEXT NOT NULL,
    feet REAL NOT NULL,
    rssi REAL NOT NULL,
    PRIMARY KEY (zone, feet)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def settings() -> dict:
    """The "bluetooth" section of the settings file, over the defaults."""
    try:
        section = json.loads(SETTINGS.read_text()).get("bluetooth", {})
    except FileNotFoundError:
        section = {}
    unknown = section.keys() - DEFAULTS.keys()
    if unknown:
        raise ValueError(f"Unknown bluetooth settings: {', '.join(sorted(unknown))}")
    return DEFAULTS | section


def connect() -> sqlite3.Connection:
    database = sqlite3.connect(DATABASE, timeout=10, isolation_level=None)
    database.row_factory = sqlite3.Row
    database.execute("PRAGMA secure_delete = ON")
    database.executescript(SCHEMA)
    columns = {row["name"] for row in database.execute("PRAGMA table_info(events)")}
    for column in {"closer", "unusual"} - columns:  # made by an earlier version
        try:
            database.execute(
                f"ALTER TABLE events ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
            )
        except sqlite3.OperationalError as error:
            # The sensor and the control center can both get here at the same time.
            if "duplicate column" not in str(error):
                raise
    if os.geteuid() == 0:
        # The control center runs as root. Leave the file to the sensor's user.
        # SQLite gives its own temporary files the same owner.
        owner = DATABASE.parent.stat()
        os.chown(DATABASE, owner.st_uid, owner.st_gid)
    return database


def get_meta(database, key: str, default):
    row = database.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_meta(database, key: str, value) -> None:
    database.execute(
        "INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value))
    )


def fits(database) -> dict[str, Fit]:
    """How signal strength maps to distance, for each sensor that was walked."""
    points: dict[str, list] = {}
    for row in database.execute("SELECT * FROM ranges"):
        points.setdefault(row["zone"], []).append((row["feet"], row["rssi"]))
    fitted = {zone: fit(measured) for zone, measured in points.items()}
    return {zone: result for zone, result in fitted.items() if result}


def purge(database, now: float, keep_days: float) -> None:
    """Delete old log entries, except ones saved with a reported incident.

    Ones without an end stay, because they are still going on.
    """
    database.execute(
        "DELETE FROM events WHERE incident IS NULL AND ended < ?",
        (now - keep_days * 86400,),
    )


def write_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE.with_suffix(".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with open(descriptor, "w") as file:
        json.dump(state, file)
    os.replace(temporary, STATE)


def read_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}
