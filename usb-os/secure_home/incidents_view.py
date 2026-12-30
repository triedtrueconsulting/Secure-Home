"""What the control center shows and changes for incidents.

view() answers GET /api/incidents, detail() one incident, and act() answers
POST /api/incidents/<action>, raising ValueError with a message for the person.
"""

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import files, incidents_export, incidents_profile, plates
from . import incidents_sources as sources
from . import incidents_store as stores
from .incidents import FACE, MAX_TRIES, evidence_of, folder_of
from .incidents_score import CHECK, HIGH, RULES, Signal
from .incidents_store import LEVELS, Store, place_of

MAX_LISTED = 200
MAX_PICTURES = 4  # of each kind
CLIP_FILE = re.compile(r"/incidents/clip/([a-z][a-z0-9_]*)/(\d+-\d+(?:[+-]\d+)?\.mp4)")
SAVED_FILE = re.compile(r"/incidents/(\d+)/([A-Za-z0-9_.+-]+\.(?:mp4|webp))")


def _started() -> bool:
    return (stores.FOLDER / "incidents.db").exists()


def view() -> dict[str, Any]:
    chosen = stores.settings()
    shared = {
        "keep_days": chosen["keep_days"],
        "kept_days": chosen["kept_days"],
        "rules": [{"text": text, "points": points} for text, points in RULES],
        "levels": {"check": CHECK, "high": HIGH},
    }
    if not _started():
        return shared | {
            "state": "starting",
            "incidents": [],
            "places": [],
            "cameras": [],
        }
    with Store() as store:
        rows = store.database.execute(
            "SELECT * FROM incidents ORDER BY start DESC LIMIT ?", (MAX_LISTED,)
        ).fetchall()
        places, cameras = _known_places(store, chosen)
        return shared | {
            "state": "running",
            "frigate": store.get("frigate", "starting"),
            "frigate_clock": store.get("frigate_clock"),
            "incidents": [summary(store, row, chosen) for row in rows],
            "places": places,
            "cameras": cameras,
        }


def summary(store: Store, row: sqlite3.Row, chosen: dict[str, Any]) -> dict[str, Any]:
    members = store.database.execute(
        "SELECT camera, place FROM signals WHERE incident = ? ORDER BY start",
        (row["id"],),
    )
    places = [
        place_of(chosen, member["camera"]) if member["camera"] else member["place"]
        for member in members
    ]
    # The places that matter most come first, because a heading shows only two.
    places = [place for place in dict.fromkeys(places) if place]
    places.sort(key=lambda p: not chosen["places"].get(p, {}).get("guarded"))
    return {
        "id": row["id"],
        "start": row["start"],
        "end": row["end"],
        "score": row["score"],
        "level": row["level"],
        "title": row["title"],
        "places": places,
        "reasons": json.loads(row["reasons"]),
        "saved": bool(row["saved"]),
        "name": row["name"],
        "note": row["note"],
    }


def _known_places(
    store: Store, chosen: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    names = {*store.get("cameras", []), *chosen["cameras"]}
    names |= {folder.name for folder in files.CLIPS.glob("*") if folder.is_dir()}
    cameras = [
        {
            "camera": name,
            "place": place_of(chosen, name),
            "ignore": bool(chosen["cameras"].get(name, {}).get("ignore")),
        }
        for name in sorted(names)
    ]
    heard = store.database.execute(
        "SELECT DISTINCT place FROM signals WHERE camera IS NULL AND place != ''"
    )
    everywhere = {c["place"] for c in cameras if not c["ignore"]}
    everywhere |= {row["place"] for row in heard} | set(chosen["places"])
    places = [
        {"guarded": False, "x": None, "y": None}
        | chosen["places"].get(name, {})
        | {"name": name}
        for name in sorted(everywhere)
    ]
    return places, cameras


def detail(incident: int) -> dict[str, Any] | None:
    """One incident with its timeline, its files and where to copy them."""
    if not _started():
        return None
    chosen, now = stores.settings(), time.time()
    with Store() as store:
        row = store.incident(incident)
        if row is None:
            return None
        evidence = evidence_of(store, incident)
        kept = {item["file"]: item for item in evidence if item["copied"]}
        waiting = [e for e in evidence if not e["copied"] and e["tries"] < MAX_TRIES]
        signals = incidents_export.placed_signals(store, incident, chosen, now)
        return summary(store, row, chosen) | {
            "profile": incidents_profile.rows(signals, True, now),
            "pictures": pictures(signals, incident, kept, chosen),
            "start_case": incidents_profile.suggestion(signals),
            "cases": [
                dict(one)
                for one in store.database.execute(
                    "SELECT id, name FROM cases JOIN case_incidents ON case_id = id"
                    " WHERE incident = ?",
                    (incident,),
                )
            ],
            "timeline": [line(signal, incident, kept, chosen) for signal in signals],
            "files": {
                "copied": len(kept),
                "waiting": len(waiting),
                "missing": len(evidence) - len(kept) - len(waiting),
                "bytes": sum(item["size"] for item in kept.values()),
            },
            "drives": [
                {"id": drive["path"], "name": drive["name"]}
                for drive in incidents_export.drives()
            ],
        }


def line(
    signal: Signal, incident: int, kept: dict[str, Any], chosen: dict[str, Any]
) -> dict[str, Any]:
    data, camera = signal.data, signal.camera
    picture = video = None
    if event := data.get("event"):
        picture = f"{camera}-{event}.webp"
        if picture in kept:
            picture = f"/incidents/{incident}/{picture}"
        else:
            picture = f"{sources.shown_from()}/api/events/{event}/thumbnail.webp"
        if data.get("video"):
            video = f"{camera}-{event}.mp4"
            if video in kept:
                video = f"/incidents/{incident}/{video}"
            else:
                video = f"{sources.shown_from()}/api/events/{event}/clip.mp4"
    if clip := data.get("clip"):
        video = f"/incidents/clip/{camera}/{clip}"
        if f"{camera}-{clip}" in kept:
            video = f"/incidents/{incident}/{camera}-{clip}"
    return {
        "key": signal.key,
        "source": signal.source,
        "kind": signal.kind,
        "start": signal.start,
        "end": signal.end,
        "place": place_of(chosen, camera) if camera else signal.place,
        "known": signal.known,
        "text": incidents_export.describe(signal, names=True, band=False),
        "plate": data.get("plate"),
        "distance": data.get("distance"),
        "reported_start": signal.reported_start,
        "correction": signal.correction,
        "notes": data.get("notes") or [],
        "picture": picture,
        "video": video,
    }


def pictures(
    signals: list[Signal], incident: int, kept: dict[str, Any], chosen: dict[str, Any]
) -> list[dict[str, str]]:
    """The few pictures that show most: faces, people, then vehicles and plates.

    A picture that turns out not to exist is left out by the page.
    """
    found: dict[str, list[dict[str, str]]] = {"face": [], "person": [], "vehicle": []}
    for signal in signals:
        event = signal.data.get("event")
        if signal.known or signal.kind not in ("person", "vehicle") or not event:
            continue
        where = f"{signal.place}, {incidents_profile.clock(signal.start)}"
        if signal.kind == "person":
            name = f"{signal.camera}-{event}{FACE}"
            address = f"{sources.shown_from()}/api/events/{event}/face.webp"
            if name in kept:
                address = f"/incidents/{incident}/{name}"
            found["face"].append({"picture": address, "text": f"Face at {where}"})
        elif (plates.photo_folder() / f"{event}-plate.jpg").exists():
            address = f"/plates/{event}-plate.jpg"
            found["vehicle"].append({"picture": address, "text": f"Plate at {where}"})
        if picture := line(signal, incident, kept, chosen)["picture"]:
            what = "Person" if signal.kind == "person" else "Vehicle"
            shown = {"picture": picture, "text": f"{what} at {where}"}
            found[signal.kind].append(shown)
    return [one for several in found.values() for one in several[:MAX_PICTURES]]


def alert() -> dict[str, Any] | None:
    """The incident to warn about: the most serious one nobody has seen yet."""
    if not _started():
        return None
    with Store() as store:
        row = store.database.execute(
            "SELECT * FROM incidents WHERE alerted > max(seen, 0)"
            " ORDER BY alerted DESC, start DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        found = summary(store, row, stores.settings())
    return found | {
        "place": " and ".join(found["places"][:2]),
        "night": bool(row["night"]),
    }


def file(path: str) -> Path | None:
    """The video or picture behind a page address, or None if it is not one."""
    if match := CLIP_FILE.fullmatch(path):
        return files.CLIPS / match[1] / "played" / match[2]
    if match := SAVED_FILE.fullmatch(path):
        return folder_of(int(match[1])) / match[2]
    return None


# Changes


def act(action: str, body: dict[str, Any]) -> None:
    actions = {
        "seen": _seen,
        "save": _save,
        "release": _release,
        "settings": _settings,
        "sign-in": _sign_in,
        "copy": _copy,
    }
    if action not in actions:
        raise ValueError("Unknown action")
    actions[action](body)


def _text(body: dict[str, Any], key: str, longest: int) -> str:
    value = body.get(key, "")
    if not isinstance(value, str) or len(value) > longest:
        raise ValueError(f"Keep it under {longest} characters")
    return value.strip()


def _change(body: dict[str, Any], change: str, *values: Any) -> None:
    if not _started():
        raise ValueError("Incidents are still starting. Try again in a minute")
    with Store() as store:
        done = store.database.execute(
            f"UPDATE incidents SET {change} WHERE id = ?", (*values, body.get("id"))
        )
        if not done.rowcount:
            raise ValueError("That incident has been deleted, or joined to another one")


def _seen(body: dict[str, Any]) -> None:
    """Mark one incident as seen, or every open alert if none is named."""
    if "id" in body:
        _change(body, "seen = max(alerted, ?)", LEVELS["low"])
    elif _started():
        with Store() as store:
            store.database.execute("UPDATE incidents SET seen = max(alerted, 0)")


def _save(body: dict[str, Any]) -> None:
    name, note = _text(body, "name", 80), _text(body, "note", 2000)
    _change(body, "saved = 1, name = ?, note = ?", name, note)


def _release(body: dict[str, Any]) -> None:
    if _started():
        with Store() as store:
            if store.database.execute(
                "SELECT 1 FROM case_incidents WHERE incident = ?", (body.get("id"),)
            ).fetchone():
                raise ValueError("A case needs this incident. Take it out there first")
    _change(body, "saved = 0")


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not 0 <= value <= 100:
        raise ValueError("That spot is off the map")
    return round(value, 1)


def _settings(body: dict[str, Any]) -> None:
    days = body.get("keep_days")
    if type(days) is not int or not 1 <= days <= 90:
        raise ValueError("Keep unsaved incidents for 1 to 90 days")
    cameras, places = {}, {}
    for camera in body.get("cameras", []):
        place = _text(camera, "place", 40)
        if not place:
            raise ValueError("Enter where each camera is")
        cameras[str(camera["camera"])] = {
            "place": place,
            "ignore": camera.get("ignore") is True,
        }
    for place in body.get("places", []):
        places[_text(place, "name", 40)] = {
            "guarded": place.get("guarded") is True,
            "x": _number(place.get("x")),
            "y": _number(place.get("y")),
        }
    settings = files.load_settings()
    settings["incidents"] = {"keep_days": days, "cameras": cameras, "places": places}
    files.save_settings(settings)


def _sign_in(body: dict[str, Any]) -> None:
    user, password = _text(body, "user", 80), body.get("password")
    if not user or not isinstance(password, str) or not password:
        raise ValueError("Enter the user name and password")
    files.write_json(sources.LOGIN, {"user": user, "password": password})


def _copy(body: dict[str, Any]) -> None:
    with Store() as store:
        incidents_export.copy_to_drive(
            store, body.get("id"), str(body.get("drive")), body.get("names") is True
        )
