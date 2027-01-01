"""Reads what every sensor has noticed and turns it into signals.

Everything here only reads. Asking again is harmless, because a signal that has
not changed is not stored twice.
"""

import json
import logging
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import files
from .incidents_score import Signal
from .incidents_store import place_of
from .wifi_watch import VISIT_GAP_SECONDS

try:
    # Added by the Bluetooth sensor
    from . import bluetooth_store
    from .bluetooth_tracker import distance
except ImportError:
    bluetooth_store = distance = None

logger = logging.getLogger(__name__)

FRIGATE = "http://127.0.0.1:5000"
# Written by the Wi-Fi protection
WIFI_EVENTS = files.STATE / "wifi-events.json"
# The Frigate account for a control screen. Entered on the Incidents page.
LOGIN = files.ETC / "frigate-login.json"
PEOPLE = {"person"}
VEHICLES = {"car", "motorcycle", "truck", "bus", "license_plate"}
# Frigate puts a delivery company's logo where a name goes. It is not a known vehicle.
LOGOS = {
    "amazon", "an_post", "canada_post", "dhl", "dpd", "fedex", "gls", "nzpost",
    "postnl", "postnord", "purolator", "royal_mail", "ups", "usps",
}  # fmt: skip

# How far a Frigate event can be from the clip it was seen in. The bridge holds the
# first picture for 3 seconds before it notes the time, and Frigate ends late.
BEFORE_CLIP_SECONDS = 5
AFTER_CLIP_SECONDS = 8
# The bridge notes a clip when it has finished playing it, so wait for that.
HOLD_SECONDS = 600
CLOCK_WARNING_SECONDS = 120
# Without clips, the same kind of animal is noted once in this time.
ANIMALS_SECONDS = 600
LONGEST_DESCRIPTION = 500
CLIP = re.compile(r"\d+-\d+(?:[+-]\d+)?\.mp4")

REPLAYED = "Frigate saw this in a clip played {late} later. Moved back to when it was recorded, to within a few seconds."
UNMATCHED = "This camera's clips reach Frigate late, and this one could not be matched. The time is when Frigate saw it, not when it happened."
CAMERA_CLOCK = "The camera's clock was {error} {side}, as measured when the clip was collected. The time was corrected by that much."
CAMERA_CLOCK_UNKNOWN = (
    "The camera's clock may have been corrected. By how much was not recorded."
)


def shown_from() -> str:
    """Where a page gets Frigate's pictures. In Lite mode the control center signs in."""
    return "/frigate" if files.load_settings()["mode"] == "lite" else FRIGATE


def spell(seconds: float) -> str:
    seconds = round(abs(seconds))
    if seconds < 120:
        return f"{seconds} seconds"
    minutes = round(seconds / 60)
    if minutes < 120:
        return f"{minutes} minutes"
    return f"{round(minutes / 60)} hours"


# Tapo clips


def read_clips(camera_folder: Path, since: float) -> list[dict[str, Any]]:
    """The bridge's own list of clips, with when each was recorded and played."""
    found = []
    try:
        lines = (camera_folder / "playback.jsonl").read_text(errors="replace")
    except FileNotFoundError:
        return []
    for line in lines.splitlines():
        try:
            clip = json.loads(line)
            if clip["recorded_end"] >= since:
                found.append(clip)
        except (ValueError, KeyError, TypeError):
            continue  # being written right now, or cut short by a power cut
    return found


def all_clips(since: float) -> dict[str, list[dict[str, Any]]]:
    folders = [f for f in files.CLIPS.glob("*") if f.is_dir()]
    return {folder.name: read_clips(folder, since) for folder in folders}


def clip_signals(
    clips: dict[str, list[dict[str, Any]]], settings: dict[str, Any]
) -> list[Signal]:
    found = []
    for camera, recordings in clips.items():
        if settings["cameras"].get(camera, {}).get("ignore"):
            continue
        for clip in recordings:
            start, error = clip["recorded_start"], clip.get("clock_error")
            correction = None
            if error is None:
                correction = CAMERA_CLOCK_UNKNOWN
            elif error:
                side = "behind" if error > 0 else "ahead"
                correction = CAMERA_CLOCK.format(error=spell(error), side=side)
            found.append(
                Signal(
                    key=f"tapo:{camera}:{clip['clip']}",
                    source="tapo",
                    kind="motion",
                    start=start,
                    end=clip["recorded_end"],
                    camera=camera,
                    place=place_of(settings, camera),
                    reported_start=start - error if error else None,
                    correction=correction,
                    data={"clip": clip["clip"]},
                )
            )
    return found


# Frigate


class SignInError(OSError):
    pass


class Frigate:
    """Asks Frigate for its events, signing in first where that is needed."""

    def __init__(self) -> None:
        self._cookie = ""
        self._refused: Any = None

    def _open(self, request: urllib.request.Request) -> Any:
        if self._cookie:
            request.add_header("Cookie", self._cookie)
        return urllib.request.urlopen(request, timeout=20)

    def open(self, path: str, **query: Any) -> Any:
        address = f"{FRIGATE}/api/{path}?{urllib.parse.urlencode(query)}"
        try:
            return self._open(urllib.request.Request(address))
        except urllib.error.HTTPError as error:
            if error.code != 401:
                raise
        self._sign_in()
        return self._open(urllib.request.Request(address))

    def _sign_in(self) -> None:
        self._cookie = ""
        login = files.read_json(LOGIN, None)
        if login is None:
            raise SignInError("needs sign-in")
        # The same wrong password over and over could lock the account.
        if login == self._refused:
            raise SignInError("sign-in refused")
        request = urllib.request.Request(
            f"{FRIGATE}/api/login",
            data=json.dumps(login).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                cookies = answer.headers.get_all("Set-Cookie") or []
        except urllib.error.HTTPError as error:
            if error.code == 401:
                self._refused = login
                raise SignInError("sign-in refused") from None
            raise
        self._cookie = "; ".join(cookie.split(";")[0] for cookie in cookies)

    def events(self, after: float, **query: Any) -> list[dict[str, Any]]:
        """Everything since a time, in pages, so a busy day is not cut off."""
        found: list[dict[str, Any]] = []
        while True:
            with self.open(
                "events",
                after=after,
                limit=200,
                offset=len(found),
                include_thumbnails=0,
                sort="date_asc",
                **query,
            ) as answer:
                page = json.load(answer)
            found += page
            if len(page) < 200:
                return found

    def clock_error(self, now: float) -> float | None:
        """How far Frigate's computer is ahead, if that is clearly wrong."""
        try:
            with self.open("stats") as answer:
                updated = json.load(answer)["service"]["last_updated"]
        except (OSError, ValueError, KeyError):
            return None
        # Frigate updates this only now and then, so a small lag means nothing.
        error = updated - now
        return error if abs(error) > CLOCK_WARNING_SECONDS else None


def event_signals(
    events: list[dict[str, Any]],
    clips: dict[str, list[dict[str, Any]]],
    settings: dict[str, Any],
    now: float,
) -> list[Signal]:
    found: list[Signal] = []
    animals: dict[str, Signal] = {}
    for event in events:
        camera, label = event["camera"], event["label"]
        if settings["cameras"].get(camera, {}).get("ignore"):
            continue
        if event.get("false_positive"):
            continue
        signal = _event_signal(event, camera, label, settings)
        if signal is None:
            continue
        data = event.get("data") or {}
        by_hand = data.get("type") == "api"
        if read_in := data.get("clip"):
            # Read from the file itself, so the times are right. See clip_reads.py.
            signal.data["clip"] = read_in
        elif camera in clips and not by_hand:
            clip = _clip_of(event["start_time"], clips[camera])
            if clip is None and now - event["start_time"] < HOLD_SECONDS:
                continue
            _move_back(signal, clip)
        if signal.kind == "animal":
            # A herd can be 50 events in one clip, and one line says enough.
            seen_in = signal.data.get("clip") or int(signal.start // ANIMALS_SECONDS)
            signal.key = f"animals:{camera}:{label}:{seen_in}"
            animals.setdefault(signal.key, signal)
            continue
        found.append(signal)
    return found + list(animals.values())


def _event_signal(
    event: dict[str, Any], camera: str, label: str, settings: dict[str, Any]
) -> Signal | None:
    data = event.get("data") or {}
    details = {
        "event": event["id"],
        "label": label,
        "snapshot": bool(event.get("has_snapshot")),
        "video": bool(event.get("has_clip")),
    }
    name = event.get("sub_label")
    if isinstance(name, list):
        name = name[0]
    known = name if name and name.lower() not in LOGOS else None
    if label in PEOPLE | VEHICLES and data.get("description"):
        # Only there if the owner set up a model that describes pictures
        details["description"] = str(data["description"])[:LONGEST_DESCRIPTION]
    if label in PEOPLE:
        kind = "person"
    elif label in VEHICLES:
        kind = "vehicle"
        details["plate"] = data.get("recognized_license_plate")
        if details["plate"]:
            details["plate_score"] = data.get("recognized_license_plate_score")
        # Added by the vehicle log
        vehicle = data.get("vehicle") or {}
        for key in ("color", "make", "model", "type", "trailer"):
            if vehicle.get(key) not in (None, "unknown"):
                details[key] = vehicle[key]
        if name and not known:
            details["logo"] = name
    elif label in files.ANIMALS:
        kind = "animal"
    elif label == "motion":
        kind = "motion"
    elif label == "unknown_device":
        # The Wi-Fi watch asked Frigate to keep this recording. Its own log entry
        # already counts, so this one only brings the video.
        kind = "marker"
    else:
        return None  # sounds, bicycles and other things that say little
    return Signal(
        key=f"frigate:{event['id']}",
        source="camera",
        kind=kind,
        start=event["start_time"],
        end=event.get("end_time"),
        camera=camera,
        place=place_of(settings, camera),
        known=known,
        data={key: value for key, value in details.items() if value is not None},
    )


def _clip_of(moment: float, clips: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The clip that was playing. Between two clips that is the next one, because its
    first picture is already there."""
    found = None
    for clip in clips:
        played = clip.get("played_start")
        if played is None:
            continue
        length = clip["recorded_end"] - clip["recorded_start"]
        if (
            played - BEFORE_CLIP_SECONDS
            <= moment
            <= played + length + AFTER_CLIP_SECONDS
        ):
            if found is None or played > found["played_start"]:
                found = clip
    return found


def _move_back(signal: Signal, clip: dict[str, Any] | None) -> None:
    """Give an event from a replayed clip the time at which it really happened."""
    if clip is None:
        signal.correction = UNMATCHED
        return
    shift = clip["recorded_start"] - clip["played_start"]
    first, last = clip["recorded_start"], clip["recorded_end"]
    signal.reported_start = signal.start
    signal.start = min(max(signal.start + shift, first), last)
    if signal.end is not None:
        signal.end = min(max(signal.end + shift, signal.start), last)
    reason = REPLAYED.format(late=spell(shift))
    if error := clip.get("clock_error"):
        side = "behind" if error > 0 else "ahead"
        reason += " " + CAMERA_CLOCK.format(error=spell(error), side=side)
    signal.correction = reason
    signal.data["clip"] = clip["clip"]


PASSED_SECONDS = 60
STAYED_SECONDS = 120


def notes(
    marks: dict[str, Any], distance_word: str | None, start: float, end: float | None
) -> list[str]:
    """What the signal of an unknown device says, in plain words. Never a name."""
    found = []
    if marks.get("closer"):
        found.append("Came closer")
    if marks.get("unusual"):
        found.append("More unknown devices than usual at that hour")
    if end is not None and end - start >= STAYED_SECONDS:
        found.append(f"Stayed about {spell(end - start)}")
    elif (
        end is not None
        and end - start < PASSED_SECONDS
        and distance_word in ("medium", "far")
        and not marks.get("closer")
    ):
        found.append("Passed by, heard for under a minute")
    return found


# Wi-Fi and Bluetooth. Neither log holds an address, so none can end up here.


def _noted(found: list[str]) -> dict[str, list[str]]:
    return {"notes": found} if found else {}


def wifi_signals(since: float, now: float) -> list[Signal]:
    found = []
    for visit in files.read_json(files.WIFI_LOG, []):
        if visit["end"] < since:
            continue
        # Further ahead than that is from before the clock was set back.
        going_on = abs(now - visit["end"]) <= VISIT_GAP_SECONDS
        found.append(
            Signal(
                key=f"wifi:{visit['start']}",
                source="wifi",
                kind="device",
                start=visit["start"],
                end=None if going_on else visit["end"],
                place=visit.get("place", ""),
                data={
                    "distance": visit["distance"],
                    "count": visit["signals"],
                    "enrolled": visit.get("enrolled_nearby", []),
                }
                | {mark: True for mark in ("closer", "unusual") if visit.get(mark)}
                | _noted(
                    notes(
                        visit,
                        visit["distance"],
                        visit["start"],
                        None if going_on else visit["end"],
                    )
                ),
            )
        )
    return found


WIFI_KINDS = {
    "attack": "radio",
    "blocked": "radio",
    "fake_network": "radio",
    "hotspot": "device",
    "camera": "offline",
    "arrival": "device",
}


def protection_signals(since: float) -> list[Signal]:
    found = []
    for event in files.read_json(WIFI_EVENTS, []):
        kind, end = WIFI_KINDS.get(event["kind"]), event.get("end")
        known = event.get("name") if event["kind"] == "arrival" else None
        if kind is None or (event["kind"] == "arrival" and not known):
            continue
        if end is not None and end < since:
            continue
        camera = event.get("camera") if event["kind"] == "camera" else None
        found.append(
            Signal(
                key=f"wifi-event:{event['id']}:{event['start']}",
                source="wifi",
                kind=kind,
                start=event["start"],
                end=end,
                camera=camera,
                place=event.get("place") or "",
                known=known,
                data={
                    "what": event["kind"],
                    "title": event["title"],
                    "distance": event.get("distance"),
                },
            )
        )
    return found


BLUETOOTH_KINDS = {
    "unknown": "device",
    "private": "device",
    "known": "device",
    "missing": "equipment",
    "moved": "equipment",
    "offline": "offline",
}


def bluetooth_signals(since: float) -> list[Signal]:
    if bluetooth_store is None or not bluetooth_store.DATABASE.exists():
        return []
    database = sqlite3.connect(
        f"file:{bluetooth_store.DATABASE}?mode=ro", uri=True, timeout=10
    )
    database.row_factory = sqlite3.Row
    try:
        rows = database.execute(
            "SELECT * FROM events WHERE ifnull(ended, started) >= ? OR ended IS NULL",
            (since,),
        ).fetchall()
    finally:
        database.close()
    found = []
    for row in rows:
        kind = BLUETOOTH_KINDS.get(row["kind"])
        if kind is None:
            continue
        data = {"what": row["kind"]}
        if kind == "device" and row["kind"] != "known":
            data |= {"distance": distance(row["peak"]), "count": row["count"]}
            # An older version of the sensor may have made this file.
            marks = {"closer", "unusual"} & set(row.keys())
            data |= {mark: True for mark in marks if row[mark]}
            data |= _noted(notes(data, data["distance"], row["started"], row["ended"]))
        elif kind == "equipment":
            data["name"] = row["name"]
        found.append(
            Signal(
                # The database can use a number again, so the time is part of the key.
                key=f"bluetooth:{row['id']}:{row['started']}",
                source="bluetooth",
                kind=kind,
                start=row["started"],
                end=row["ended"],
                place=row["zone"] or "",
                known=row["name"] if row["kind"] == "known" else None,
                data=data,
            )
        )
    return found
