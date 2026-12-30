"""What the control center shows and changes for license plates.

view() answers GET /api/plates, detail() one plate, and act() answers
POST /api/plates/<action>, raising ValueError with a message for the person.
"""

import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import files, incidents_view
from . import incidents_sources as sources
from . import incidents_store as stores
from .incidents_store import VISIT_SECONDS, Store, place_of, plain_plate
from .plates import LOOKS, SIGNAL, Names, keep_days, photo_folder

LONGEST_KEEP_DAYS = 730
MAX_SHOWN = 200
PHOTO_FILE = re.compile(r"/plates/(\d+\.\d+-[a-z0-9]+)(-plate)?\.jpg")
# Characters that cameras mix up. All in one group count as the same when comparing.
ALIKE = str.maketrans("OQDILZSBG", "000112586")


def file(path: str) -> Path | None:
    """The picture behind a page address, or None if it is not one."""
    match = PHOTO_FILE.fullmatch(path)
    return photo_folder() / path.removeprefix("/plates/") if match else None


# Showing


def _started() -> bool:
    return (stores.FOLDER / "incidents.db").exists()


def _by_plate(store: Store, names: Names) -> dict[str, list[sqlite3.Row]]:
    found: dict[str, list[sqlite3.Row]] = {}
    for row in store.database.execute(
        "SELECT * FROM sightings WHERE reading != '' ORDER BY start DESC"
    ):
        found.setdefault(names.plate(row["reading"], row["event"]), []).append(row)
    return found


def _visits(rows: list[sqlite3.Row]) -> list[float]:
    """When it came, newest first. Seen again soon after is still the same visit."""
    starts: list[float] = []
    last = 0.0
    for start in sorted(row["start"] for row in rows):
        if not starts or start - last > VISIT_SECONDS:
            starts.append(start)
        last = start
    return starts[::-1]


def _looks(rows: list[sqlite3.Row]) -> dict[str, str | None]:
    """The most frequent answer to each question. One bad night picture can be wrong."""
    looks: dict[str, str | None] = {}
    for look in LOOKS:
        answers = [row[look] for row in rows if row[look]]
        looks[look] = max(answers, key=answers.count) if answers else None
    return looks


def _photo(row: sqlite3.Row) -> str:
    if row["photo"]:
        return f"/plates/{row['event']}.jpg"
    return f"{sources.shown_from()}/api/events/{row['event']}/thumbnail.jpg"


def _close(row: sqlite3.Row) -> str | None:
    """The plate itself, large enough to compare with what was read."""
    name = f"{row['event']}-plate.jpg"
    return f"/plates/{name}" if (photo_folder() / name).exists() else None


def _summary(
    plate: str, rows: list[sqlite3.Row], written: dict[str, sqlite3.Row]
) -> dict[str, Any]:
    own = written.get(plate)
    listed = next((row["listed"] for row in rows if row["listed"]), None)
    known = bool(own and own["known"])
    clearest = max(
        rows, key=lambda row: (row["photo"], row["score"] or 0), default=None
    )
    return {
        "plate": plate,
        "name": (own["name"] if own else "") or listed or "",
        "note": own["note"] if own else "",
        "known": known or bool(listed),
        "listed": bool(listed),
        "looks": _looks(rows),
        "visits": len(_visits(rows)),
        "first": rows[-1]["start"] if rows else None,
        "last": rows[0]["start"] if rows else None,
        "picture": _photo(clearest) if clearest else None,
        "close": _close(clearest) if clearest else None,
    }


def _written(store: Store) -> dict[str, sqlite3.Row]:
    return {row["plate"]: row for row in store.database.execute("SELECT * FROM plates")}


def view() -> dict[str, Any]:
    chosen = files.load_settings()
    shared = {
        "keep_days": keep_days(chosen),
        "reads_plates": files.way_to_run(chosen) != "lite",
    }
    if not _started():
        return shared | {"plates": []}
    with Store() as store:
        names, written = Names(store), _written(store)
        found = _by_plate(store, names)
        for plate in written:  # a page the owner wrote on stays, also without visits
            found.setdefault(plate, [])
        pages = [_summary(plate, rows, written) for plate, rows in found.items()]
        cases = _case_plates(store, names)
    for page in pages:
        page["case"] = cases.get(page["plate"])
    return shared | {"plates": sorted(pages, key=lambda p: -(p["last"] or 0))}


def _case_plates(store: Store, names: Names) -> dict[str, int]:
    rows = store.database.execute(
        "SELECT id, plate FROM cases WHERE plate != '' ORDER BY closed IS NULL"
    )
    return {names.plate(row["plate"]): row["id"] for row in rows}


def detail(address: str) -> dict[str, Any] | None:
    """Everything saved about one plate."""
    if not _started():
        return None
    chosen = stores.settings()
    with Store() as store:
        names, written = Names(store), _written(store)
        plate = names.plate(address)
        found = _by_plate(store, names)
        rows = found.get(plate, [])
        if not rows and plate not in written:
            return None
        incidents = _incidents(store, rows, chosen)
        cases = _cases(store, plate, names, [one["id"] for one in incidents])
        readings: dict[str, int] = {}
        for row in rows:
            readings[row["reading"]] = readings.get(row["reading"], 0) + 1
        joined = sorted(r for r, target in names.joined.items() if target == plate)
        return _summary(plate, rows, written) | {
            "keep_days": keep_days(chosen["all"]),
            "times": _visits(rows),
            "sightings": [_sighting(row, chosen) for row in rows[:MAX_SHOWN]],
            "seen": len(rows),
            "readings": readings,
            "joined": joined,
            "incidents": incidents,
            "cases": cases,
            "alike": _alike(store, plate, found, written),
        }


def _sighting(row: sqlite3.Row, chosen: dict[str, Any]) -> dict[str, Any]:
    video = None
    if row["clip"]:
        video = f"/incidents/clip/{row['camera']}/{row['clip']}"
    elif row["video"]:
        video = f"{sources.shown_from()}/api/events/{row['event']}/clip.mp4"
    return {
        "event": row["event"],
        "start": row["start"],
        "place": place_of(chosen, row["camera"]),
        "reading": row["reading"],
        "corrected": row["corrected"],
        "score": row["score"],
        "looks": {look: row[look] for look in LOOKS},
        "correction": row["correction"],
        "picture": _photo(row),
        "close": _close(row),
        "video": video,
    }


def _incidents(
    store: Store, rows: list[sqlite3.Row], chosen: dict[str, Any]
) -> list[dict[str, Any]]:
    keys = {f"{SIGNAL}{row['event']}" for row in rows}
    ids = {
        row["incident"]
        for row in store.database.execute(
            "SELECT key, incident FROM signals"
            " WHERE kind = 'vehicle' AND incident IS NOT NULL"
        )
        if row["key"] in keys
    }
    found = [store.incident(number) for number in ids]
    summaries = [
        incidents_view.summary(store, row, chosen) for row in found if row is not None
    ]
    wanted = ("id", "start", "title", "name", "places", "level", "saved")
    return sorted(
        ({key: one[key] for key in wanted} for one in summaries),
        key=lambda one: -one["start"],
    )


def _cases(
    store: Store, plate: str, names: Names, incidents: list[int]
) -> list[dict[str, Any]]:
    linked = {
        row["case_id"]
        for row in store.database.execute("SELECT * FROM case_incidents")
        if row["incident"] in incidents
    }
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "closed": row["closed"] is not None,
            "watched": bool(row["plate"]) and names.plate(row["plate"]) == plate,
        }
        for row in store.database.execute("SELECT * FROM cases ORDER BY opened DESC")
        if row["id"] in linked or (row["plate"] and names.plate(row["plate"]) == plate)
    ]


def nearly(one: str, other: str) -> bool:
    """Whether two readings could be the same plate with one mistake in it."""
    first, second = one.translate(ALIKE), other.translate(ALIKE)
    if min(len(first), len(second)) < 4 or abs(len(first) - len(second)) > 1:
        return first == second
    if len(first) == len(second):
        return sum(a != b for a, b in zip(first, second, strict=True)) <= 1
    short, long = sorted((first, second), key=len)
    return any(long[:i] + long[i + 1 :] == short for i in range(len(long)))


def _alike(
    store: Store,
    plate: str,
    found: dict[str, list[sqlite3.Row]],
    written: dict[str, sqlite3.Row],
) -> list[dict[str, Any]]:
    """Other pages that may be a misreading of this one. Only the owner joins them."""
    apart = {
        frozenset((row["one"], row["other"]))
        for row in store.database.execute("SELECT * FROM plates_apart")
    }
    others = {*found, *written} - {plate}
    return [
        _summary(other, found.get(other, []), written)
        for other in sorted(others)
        if nearly(plate, other) and frozenset((plate, other)) not in apart
    ]


# Changes


def act(action: str, body: dict[str, Any]) -> None:
    actions: dict[str, Callable[[Store, dict[str, Any]], None]] = {
        "save": _save,
        "join": _join,
        "separate": _separate,
        "apart": _apart,
        "correct": _correct,
        "delete": _delete,
    }
    if action == "settings":
        _settings(body)
        return
    if action not in actions:
        raise ValueError("Unknown action")
    if not _started():
        raise ValueError("Secure Home is still starting. Try again in a minute")
    now = time.time()
    with Store() as store:
        with store.changing():
            actions[action](store, body)
        # Past visits follow too. A vehicle that is now known no longer starts an
        # incident, and one that is not known anymore does.
        store.add(Names(store).apply(store.vehicles()), now)
        store.rate_all(now)


def _typed(body: dict[str, Any], key: str) -> str:
    value = body.get(key)
    plate = plain_plate(value) if isinstance(value, str) else ""
    if not 2 <= len(plate) <= 12:
        raise ValueError("Enter the plate with 2 to 12 letters and numbers")
    return plate


def _save(store: Store, body: dict[str, Any]) -> None:
    plate = Names(store).plate(_typed(body, "plate"))
    texts = {}
    for key, longest in (("name", 80), ("note", 2000)):
        value = body.get(key, "")
        if not isinstance(value, str) or len(value) > longest:
            raise ValueError(f"Keep each entry short, up to {longest} characters here")
        texts[key] = value.strip()
    known = body.get("known") is True
    if known and not texts["name"]:
        raise ValueError("Give a vehicle you know a name, such as Feed delivery")
    if any(texts.values()):
        store.database.execute(
            "INSERT OR REPLACE INTO plates (plate, name, note, known)"
            " VALUES (?, ?, ?, ?)",
            (plate, texts["name"], texts["note"], known),
        )
    else:
        store.database.execute("DELETE FROM plates WHERE plate = ?", (plate,))


def _join(store: Store, body: dict[str, Any]) -> None:
    """Treat every reading of one plate as another one, now and from now on."""
    names = Names(store)
    # The page itself moves, so its own reading counts and not where it points.
    old, new = _typed(body, "plate"), names.plate(_typed(body, "into"))
    if old == new:
        raise ValueError("That is already the same page")
    database = store.database
    database.execute("UPDATE plate_readings SET plate = ? WHERE plate = ?", (new, old))
    database.execute("DELETE FROM plate_readings WHERE reading = ?", (new,))
    database.execute("INSERT OR REPLACE INTO plate_readings VALUES (?, ?)", (old, new))
    written = _written(store)
    if old in written:
        # Nothing the owner wrote is lost. The page that stays decides who is known.
        moving, there = written[old], written.get(new)
        name, note, known = moving["name"], moving["note"], moving["known"]
        if there:
            parts = [there["note"], moving["note"]]
            if moving["name"] and moving["name"] != there["name"]:
                parts.append(f"Also named: {moving['name']}")
            name, known = there["name"] or name, there["known"]
            note = "\n".join(part for part in parts if part)
        database.execute(
            "INSERT OR REPLACE INTO plates (plate, name, note, known)"
            " VALUES (?, ?, ?, ?)",
            (new, name, note, known),
        )
        database.execute("DELETE FROM plates WHERE plate = ?", (old,))


def _separate(store: Store, body: dict[str, Any]) -> None:
    store.database.execute(
        "DELETE FROM plate_readings WHERE reading = ?", (_typed(body, "reading"),)
    )


def _apart(store: Store, body: dict[str, Any]) -> None:
    """Stop offering to join two plates that only look alike."""
    pair = sorted((_typed(body, "plate"), _typed(body, "other")))
    store.database.execute("INSERT OR IGNORE INTO plates_apart VALUES (?, ?)", pair)


def _correct(store: Store, body: dict[str, Any]) -> None:
    """Give one visit another plate, or take the correction back."""
    corrected = _typed(body, "corrected") if body.get("corrected") else None
    done = store.database.execute(
        "UPDATE sightings SET corrected = ? WHERE event = ? AND reading != ''",
        (corrected, body.get("event")),
    )
    if not done.rowcount:
        raise ValueError("That visit has been deleted")


def _delete(store: Store, body: dict[str, Any]) -> None:
    """Delete a page. Incidents and cases keep their own record of the visit."""
    names = Names(store)
    plate = names.plate(_typed(body, "plate"))
    events = [row["event"] for row in _by_plate(store, names).get(plate, [])]
    # The empty row stops the visit from being logged again from Frigate.
    blank = ", ".join(f"{look} = NULL" for look in LOOKS)
    store.database.executemany(
        "UPDATE sightings SET reading = '', corrected = NULL, listed = NULL,"
        f" score = NULL, clip = NULL, photo = 0, {blank} WHERE event = ?",
        [(event,) for event in events],
    )
    for event in events:
        for name in (f"{event}.jpg", f"{event}-plate.jpg"):
            (photo_folder() / name).unlink(missing_ok=True)
    for table in ("plates", "plate_readings"):
        store.database.execute(f"DELETE FROM {table} WHERE plate = ?", (plate,))
    store.database.execute(
        "DELETE FROM plates_apart WHERE one = ? OR other = ?", (plate, plate)
    )


def _settings(body: dict[str, Any]) -> None:
    days = body.get("keep_days")
    if type(days) is not int or not 1 <= days <= LONGEST_KEEP_DAYS:
        raise ValueError(f"Keep visits for 1 to {LONGEST_KEEP_DAYS} days")
    settings = files.load_settings()
    settings["plates"] = {"keep_days": days}
    files.save_settings(settings)
