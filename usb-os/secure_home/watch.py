"""What the Watch page shows: camera alerts, latest pictures and recent activity."""

import json
import logging
import re
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import cameras, files

try:
    # Added by the Bluetooth sensor
    from . import bluetooth_view
except ImportError:
    bluetooth_view = None

logger = logging.getLogger(__name__)

FRIGATE = "http://127.0.0.1:5000"
RECENT_SECONDS = 24 * 3600
MAX_ACTIVITY = 30
MAX_VEHICLES = 50
PICTURE_WIDTH = 480
# One at a time: making a picture from a video is the slowest thing done here.
_making_picture = threading.Lock()


def ask_frigate(path: str, body: dict[str, Any] | None = None, **query: Any) -> Any:
    """Frigate's answer, or None if it is not running here or is signed out."""
    request = urllib.request.Request(
        f"{FRIGATE}/api/{path}?{urllib.parse.urlencode(query)}",
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=3) as response:
            return json.load(response)
    except (OSError, ValueError):
        return None


def camera_alert(settings: dict[str, Any]) -> dict | None:
    """The newest night alert from Frigate that nobody has marked as seen."""
    if settings["mode"] != "full":
        return None
    reviews = ask_frigate(
        "review", severity="alert", reviewed=0, after=time.time() - RECENT_SECONDS
    )
    for review in sorted(reviews or [], key=lambda r: -float(r["start_time"])):
        start = float(review["start_time"])
        if not files.is_night(settings, start):
            continue
        data = review.get("data") or {}
        return {
            "id": review["id"],
            "start": start,
            "place": review["camera"],
            "distance": None,
            "night": True,
            "objects": sorted(
                {o.removesuffix("-verified") for o in data.get("objects", [])}
            ),
            "names": data.get("sub_labels") or [],
            "events": data.get("detections") or [],
        }
    return None


def dismiss_camera_alerts(_body: dict[str, Any]) -> None:
    reviews = ask_frigate(
        "review", severity="alert", reviewed=0, after=time.time() - RECENT_SECONDS
    )
    if reviews is None:
        raise ValueError("Frigate did not answer. Try again in a minute")
    settings = files.load_settings()
    ids = [
        review["id"]
        for review in reviews
        if files.is_night(settings, float(review["start_time"]))
    ]
    if ids and ask_frigate("reviews/viewed", {"ids": ids, "reviewed": True}) is None:
        raise ValueError("Frigate did not save that. Try again in a minute")


def clips() -> list[dict[str, Any]]:
    """Tapo clips on this computer, newest first."""
    found = []
    for path in files.CLIPS.glob("*/played/*.mp4"):
        # A third number, if there is one, is the camera's clock error.
        start, end = re.match(r"(\d+)-(\d+)", path.stem).groups()
        found.append(
            {
                "camera": path.parts[-3],
                "start": int(start),
                "end": int(end),
                "file": path.stem,
            }
        )
    found.sort(key=lambda clip: clip["start"], reverse=True)
    return found


def _from_clips(since: float) -> tuple[list[dict], list[dict]]:
    found = clips()
    shown, newest = [], {}
    for clip in found:
        address = f"/clips/{clip['camera']}/{clip['file']}"
        newest.setdefault(clip["camera"], (clip["start"], f"{address}.jpg"))
        if clip["start"] >= since:
            shown.append(
                {
                    "kind": "camera",
                    "time": clip["start"],
                    "what": "Movement",
                    "place": clip["camera"],
                    "picture": f"{address}.jpg",
                    "clip": f"{address}.mp4",
                }
            )
    names = [*cameras.list_cameras(), *newest]
    pictures = []
    for name in dict.fromkeys(names):
        moment, picture = newest.get(name, (None, None))
        pictures.append({"name": name, "time": moment, "picture": picture})
    return shown, pictures


def _from_frigate(since: float) -> tuple[list[dict], list[dict]]:
    events = ask_frigate("events", after=since, limit=MAX_ACTIVITY) or []
    shown, newest = [], {}
    for event in events:
        address = f"{FRIGATE}/api/events/{event['id']}"
        newest.setdefault(event["camera"], event["start_time"])
        shown.append(
            {
                "kind": "camera",
                "id": event["id"],
                "time": event["start_time"],
                "what": event["label"],
                "name": event.get("sub_label"),
                "plate": (event.get("data") or {}).get("recognized_license_plate"),
                "place": event["camera"],
                "picture": f"{address}/snapshot.jpg?height=360"
                if event.get("has_snapshot")
                else f"{address}/thumbnail.jpg",
                "clip": f"{address}/clip.mp4" if event.get("has_clip") else None,
            }
        )
    config = ask_frigate("config") or {}
    pictures = [
        {
            "name": name,
            "time": newest.get(name),
            # The changing number makes the browser fetch a new picture each minute.
            "picture": f"{FRIGATE}/api/{name}/latest.jpg?height=240&t={int(time.time() // 60)}",
        }
        for name, camera in config.get("cameras", {}).items()
        if camera.get("enabled", True)
    ]
    return shown, pictures


def _from_sensors(since: float) -> list[dict]:
    visits = files.read_json(files.WIFI_LOG, [])
    current = files.read_json(files.WIFI_NOW, {}).get("visit")
    if current and current["start"] not in {visit["start"] for visit in visits}:
        visits = [*visits, current]
    shown = [
        {
            "kind": "wifi",
            "time": visit["start"],
            "count": visit["signals"],
            "place": visit.get("place"),
            "distance": visit["distance"],
        }
        for visit in visits
        if visit["start"] >= since
    ]
    shown += [
        {
            "kind": "protection",
            "time": event["start"],
            "what": event["title"],
            "place": event["place"],
            "distance": event["distance"],
            "held": event["outcome"] == "silent",
        }
        for event in files.read_json(files.WIFI_EVENTS, [])
        if event["start"] >= since
    ]
    bluetooth = bluetooth_view.view() if bluetooth_view else {}
    shown += [
        {
            "kind": "bluetooth",
            "time": event["started"],
            "count": event["count"],
            "place": event["zone"],
            "distance": event["distance"],
            "held": event["outcome"] == "silent",
        }
        for event in bluetooth.get("events", [])
        if event["kind"] in ("unknown", "private") and event["started"] >= since
    ]
    return shown


def summary() -> dict[str, Any]:
    mode = files.load_settings()["mode"]
    since = time.time() - RECENT_SECONDS
    seen, pictures = [], []
    if mode == "full":
        seen, pictures = _from_frigate(since)
    else:
        seen, pictures = _from_clips(since)
    activity = seen + _from_sensors(since)
    activity.sort(key=lambda item: item["time"], reverse=True)
    return {"cameras": pictures, "activity": activity[:MAX_ACTIVITY]}


def vehicles() -> dict[str, Any]:
    """The vehicle log, which only this project's own build of Frigate has."""
    found = None
    if files.load_settings()["mode"] == "full":
        found = ask_frigate("vehicles", limit=MAX_VEHICLES)
    if not isinstance(found, list):
        return {"available": False, "vehicles": []}
    for vehicle in found:
        vehicle["picture"] = f"{FRIGATE}/api/events/{vehicle['id']}/thumbnail.jpg"
    return {"available": True, "vehicles": found}


def picture(clip: Path) -> bytes | None:
    """A small still from a clip, made once and then kept as long as the clip."""
    if not clip.exists():
        return None
    camera = clip.parts[-3]
    folder = files.DATA / "pictures" / camera
    saved = folder / f"{clip.stem}.jpg"
    with _making_picture:
        if saved.exists():
            return saved.read_bytes()
        # The first second is often blurred while the camera wakes up.
        image = _still(clip, 1) or _still(clip, 0)
        if not image:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.jpg"):
            if not clip.with_name(f"{old.stem}.mp4").exists():
                old.unlink()
        temporary = saved.with_suffix(".tmp")
        temporary.write_bytes(image)
        temporary.replace(saved)
        return image


def _still(clip: Path, second: int) -> bytes:
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "1"]
    command += ["-ss", str(second), "-i", str(clip), "-frames:v", "1"]
    command += ["-vf", f"scale={PICTURE_WIDTH}:-2", "-q:v", "5"]
    command += ["-f", "image2pipe", "-c:v", "mjpeg", "-"]
    try:
        # The video comes from a camera, so it is not opened with administrator rights.
        result = subprocess.run(
            command, capture_output=True, timeout=30, user="secure-home"
        )
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("No picture from %s: %s", clip.name, error)
        return b""
    return result.stdout if result.returncode == 0 else b""
