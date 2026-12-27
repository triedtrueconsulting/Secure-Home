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
LARGE_WIDTH = 960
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


def visits(config: dict[str, Any], since: float, limit: int) -> list | None:
    """What Frigate saw, without animals. A herd would push everything else out."""
    tracked = {
        label
        for camera in config.get("cameras", {}).values()
        for label in (camera.get("objects") or {}).get("track") or []
    }
    # The last two are what other parts of Secure-Home tell Frigate to keep.
    wanted = (tracked - files.ANIMALS) | {"motion", "unknown_device"}
    labels = ",".join(sorted(wanted)) if tracked else "all"
    return ask_frigate(
        "events", after=since, limit=limit, include_thumbnails=0, labels=labels
    )


def camera_alert(settings: dict[str, Any]) -> dict | None:
    """The newest alert from Frigate in the alert hours that nobody marked as seen."""
    if settings["mode"] != "full":
        return None
    reviews = ask_frigate(
        "review", severity="alert", reviewed=0, after=time.time() - RECENT_SECONDS
    )
    for review in sorted(reviews or [], key=lambda r: -float(r["start_time"])):
        start = float(review["start_time"])
        if not files.may_alert(settings, start):
            continue
        data = review.get("data") or {}
        return {
            "id": review["id"],
            "start": start,
            "place": review["camera"],
            "distance": None,
            "night": files.is_night(settings, start),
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
        if files.may_alert(settings, float(review["start_time"]))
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
        newest.setdefault(clip["camera"], (clip["start"], address))
        if clip["start"] >= since:
            shown.append(
                {
                    "kind": "camera",
                    "time": clip["start"],
                    "what": "Movement",
                    "place": clip["camera"],
                    "picture": f"{address}.jpg",
                    "large": f"{address}.large.jpg",
                    "clip": f"{address}.mp4",
                }
            )
    tapo = cameras.list_cameras()
    pictures = []
    for name in dict.fromkeys([*tapo, *newest]):
        moment, address = newest.get(name, (None, None))
        pictures.append(
            {
                "name": name,
                "time": moment,
                "picture": address and f"{address}.jpg",
                "large": address and f"{address}.large.jpg",
                "can_go_live": name in tapo,
            }
        )
    return shown, pictures


def _from_frigate(since: float) -> tuple[list[dict], list[dict]]:
    config = ask_frigate("config")
    if config is None:
        # Frigate is starting or has stopped. The Tapo clips and live view still work.
        return _from_clips(since)
    events = visits(config, since, MAX_ACTIVITY) or []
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
                "large": f"{address}/snapshot.jpg?height=720"
                if event.get("has_snapshot")
                else None,
                "clip": f"{address}/clip.mp4" if event.get("has_clip") else None,
            }
        )
    # Frigate only replays Tapo clips, so its latest picture of those cameras can be
    # hours old. The clip itself says when it was recorded.
    tapo = {camera["name"]: camera for camera in _from_clips(since)[1]}
    pictures = []
    for name, camera in config.get("cameras", {}).items():
        if not camera.get("enabled", True):
            continue
        if name in tapo:
            pictures.append(tapo[name])
            continue
        # The changing number makes the browser fetch a new picture each minute.
        latest = f"{FRIGATE}/api/{name}/latest.jpg?t={int(time.time() // 60)}"
        pictures.append(
            {
                "name": name,
                "time": newest.get(name),
                "picture": f"{latest}&height=240",
                "large": f"{latest}&height=540",
                "current": True,
                "can_go_live": False,
            }
        )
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


def picture(clip: Path, large: bool = False) -> bytes | None:
    """A still from a clip, made once and then kept as long as the clip."""
    if not clip.exists():
        return None
    # The camera's name, or the number of the incident that keeps this clip
    owner = clip.parts[-3] if clip.parent.name == "played" else clip.parent.name
    folder = files.DATA / "pictures" / owner
    width = LARGE_WIDTH if large else PICTURE_WIDTH
    saved = folder / f"{clip.stem}{'.large' if large else ''}.jpg"
    with _making_picture:
        if saved.exists():
            return saved.read_bytes()
        # The first second is often blurred while the camera wakes up.
        image = _still(clip, 1, width) or _still(clip, 0, width)
        if not image:
            return None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for old in folder.glob("*.jpg"):
                if not clip.with_name(f"{old.name.split('.')[0]}.mp4").exists():
                    old.unlink()
            temporary = saved.with_suffix(".tmp")
            temporary.write_bytes(image)
            temporary.replace(saved)
        except OSError as error:  # it can still be shown
            logger.warning("Could not keep a picture: %s", error)
        return image


def _still(clip: Path, second: int, width: int) -> bytes:
    command = ["ffmpeg", "-nostdin", "-loglevel", "error", "-threads", "1"]
    command += ["-ss", str(second), "-i", "fd:", "-frames:v", "1"]
    command += ["-vf", f"scale={width}:-2", "-q:v", "5"]
    command += ["-f", "image2pipe", "-c:v", "mjpeg", "-"]
    try:
        # The video comes from a camera, so it is not opened with administrator
        # rights. Kept clips are private, so ffmpeg gets only this one file.
        with clip.open("rb") as video:
            result = subprocess.run(
                command,
                stdin=video,
                capture_output=True,
                timeout=30,
                user="secure-home",
            )
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("No picture from %s: %s", clip.name, error)
        return b""
    return result.stdout if result.returncode == 0 else b""
