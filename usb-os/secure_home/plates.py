"""Logs each vehicle whose plate was read, with a small picture. Runs in the service.

It only holds what the owner's own cameras saw. Nothing is looked up elsewhere, and
nobody is recognized: the log is about plates, not about people. Visits are deleted
on a schedule, except those in an incident the owner keeps. The page is plates_view.py.
"""

import logging
import shutil
import urllib.error
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from . import files
from . import incidents_sources as sources
from . import incidents_store as stores
from .incidents_score import Signal
from .incidents_store import Store, plain_plate

logger = logging.getLogger(__name__)

KEEP_DAYS = 90
MAX_PHOTO_TRIES = 5
# So that a long list of old visits doesn't hold up new incidents
PHOTOS_AT_ONCE = 5
PHOTO_READY_SECONDS = 10  # Frigate writes the last picture just after the end
FREE_BYTES = 1_000_000_000
LOOKS = ("color", "make", "model", "type", "trailer")
SIGNAL = "frigate:"


def keep_days(settings: dict[str, Any] | None = None) -> int:
    settings = settings or files.load_settings()
    return settings.get("plates", {}).get("keep_days", KEEP_DAYS)


def photo_folder() -> Path:
    return stores.FOLDER / "plates"


# What the owner decided about plates


class Names:
    """Joined and corrected plates, and the vehicles the owner knows."""

    def __init__(self, store: Store) -> None:
        database = store.database
        self.joined = {
            row["reading"]: row["plate"]
            for row in database.execute("SELECT * FROM plate_readings")
        }
        self.corrected = {
            row["event"]: row["corrected"]
            for row in database.execute(
                "SELECT event, corrected FROM sightings WHERE corrected IS NOT NULL"
            )
        }
        self.known = {
            row["plate"]: row["name"]
            for row in database.execute("SELECT * FROM plates WHERE known = 1")
        }

    def plate(self, reading: str, event: str | None = None) -> str:
        """The plate a reading stands for. A correction by hand comes first."""
        if found := self.corrected.get(event or ""):
            return self.joined.get(found, found)
        plain = plain_plate(reading)
        return self.joined.get(plain, plain)

    def apply(self, signals: Iterable[Signal]) -> list[Signal]:
        """Use the owner's plates and names, and keep what the camera read."""
        signals = list(signals)
        for signal in signals:
            data = signal.data
            if signal.kind != "vehicle" or not data.get("plate"):
                continue
            reading = data.pop("read", None) or data["plate"]
            listed = data.pop("listed", None) if "listed" in data else signal.known
            plate = self.plate(reading, data.get("event"))
            data["plate"] = reading
            if plate != plain_plate(reading):
                data["plate"], data["read"] = plate, reading
            signal.known = listed
            if name := self.known.get(plate):
                signal.known = name
                data["listed"] = listed
        return signals


def remember(store: Store, signals: Iterable[Signal]) -> None:
    """Log each vehicle whose plate was read. Asking again only fills in details."""
    rows = []
    for signal in signals:
        data = signal.data
        if signal.kind != "vehicle" or not data.get("plate") or "event" not in data:
            continue
        rows.append(
            {
                "event": data["event"],
                "reading": plain_plate(data.get("read") or data["plate"]),
                "start": signal.start,
                "end": signal.end,
                "camera": signal.camera,
                "score": data.get("plate_score"),
                "clip": data.get("clip"),
                "video": bool(data.get("video")),
                "listed": data["listed"] if "listed" in data else signal.known,
                "correction": signal.correction,
            }
            | {look: data.get(look) for look in LOOKS}
        )
    rows = [row for row in rows if row["reading"]]
    if not rows:
        return
    names = ", ".join(rows[0])
    marks = ", ".join(f":{name}" for name in rows[0])
    changes = ", ".join(f"{name} = excluded.{name}" for name in rows[0])
    with store.changing():
        # An empty reading marks a visit that the owner deleted.
        store.database.executemany(
            f"INSERT INTO sightings ({names}) VALUES ({marks})"
            f" ON CONFLICT (event) DO UPDATE SET {changes} WHERE reading != ''",
            rows,
        )


def read_past(
    store: Store,
    frigate: sources.Frigate,
    settings: dict[str, Any],
    now: float,
) -> None:
    """Once, log the visits from before this page existed that Frigate still has."""
    if store.get("plates_read"):
        return
    since = now - keep_days(settings["all"]) * 86400
    remember(store, store.vehicles())
    events = frigate.events(since, labels=",".join(sorted(sources.VEHICLES)))
    clips = sources.all_clips(since)
    remember(store, sources.event_signals(events, clips, settings, now))
    store.put("plates_read", True)


def tidy(store: Store, now: float, settings: dict[str, Any]) -> None:
    """Delete visits past their time, unless they belong to a kept incident."""
    limit = now - keep_days(settings["all"]) * 86400
    with store.changing():
        store.database.execute(
            "DELETE FROM sightings WHERE start < ? AND NOT EXISTS"
            " (SELECT 1 FROM signals JOIN incidents ON incidents.id = incident"
            f" WHERE saved = 1 AND key = '{SIGNAL}' || event)",
            (limit,),
        )
        # What the owner wrote stays. A joined reading without any of it is not needed.
        store.database.execute(
            "DELETE FROM plate_readings WHERE plate NOT IN (SELECT plate FROM plates)"
            " AND plate NOT IN (SELECT reading FROM sightings)"
            " AND reading NOT IN (SELECT reading FROM sightings)"
        )
    wanted = {
        row["event"]
        for row in store.database.execute(
            "SELECT event FROM sightings WHERE reading != ''"
        )
    }
    for photo in photo_folder().glob("*.jpg"):
        if photo.stem.removesuffix("-plate") not in wanted:
            photo.unlink(missing_ok=True)


def keep_photos(store: Store, frigate: sources.Frigate, now: float) -> None:
    """Copy a small picture of each visit, because Frigate deletes its own sooner."""
    waiting = store.database.execute(
        "SELECT event, photo_tries FROM sightings WHERE photo = 0 AND reading != ''"
        " AND end < ? AND photo_tries < ? AND photo_next <= ?"
        " ORDER BY start DESC LIMIT ?",
        (now - PHOTO_READY_SECONDS, MAX_PHOTO_TRIES, now, PHOTOS_AT_ONCE),
    ).fetchall()
    if not waiting:
        return
    folder = photo_folder()
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < FREE_BYTES:
        return
    for row in waiting:
        event = row["event"]
        path = f"events/{event}"
        photo = _fetch(frigate, f"{path}/snapshot.jpg", crop=1, quality=80, bbox=0)
        photo = photo or _fetch(frigate, f"{path}/thumbnail.jpg")
        if photo:
            _write(folder / f"{event}.jpg", photo)
            # Only this project's own build of Frigate keeps the plate itself.
            if close := _fetch(frigate, f"{path}/plate.jpg"):
                _write(folder / f"{event}-plate.jpg", close)
        store.database.execute(
            "UPDATE sightings SET photo = ?, photo_tries = photo_tries + 1,"
            " photo_next = ? WHERE event = ?",
            (bool(photo), now + 60 * 4 ** row["photo_tries"], event),
        )


def _fetch(frigate: sources.Frigate, path: str, **query: Any) -> bytes | None:
    try:
        with frigate.open(path, **query) as answer:
            if answer.headers.get_content_type() == "image/jpeg":
                return answer.read()
    except urllib.error.HTTPError:  # it has no such picture
        pass
    return None


def _write(path: Path, image: bytes) -> None:
    partial = path.with_suffix(".part")
    partial.write_bytes(image)
    partial.replace(path)
