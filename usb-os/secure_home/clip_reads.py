"""On a TrueNAS: what its reader found in the clips, in the place of Frigate.

The reader (truenas/reader/read.py) is a program in a container of its own, so that it
can't slow or stop the cameras. It leaves files here, and this hands them to the
incidents and the plate log, which don't have to know that it is not Frigate.

It works on pictures that anybody can walk into, so its files are read like those of a
stranger: only what fits is used.
"""

import email.message
import json
import logging
import re
import time
import urllib.error
import urllib.response
from pathlib import Path
from typing import Any

from . import files
from . import incidents_sources as sources

logger = logging.getLogger(__name__)

NUMBER = r"\d{9,11}\.\d{6}-[a-z0-9]{6}"
RESULT = re.compile(r"(\d{9,11})-(\d{9,11})(?:[+-]\d+)?\.json")
PICTURE = re.compile(
    rf"events/({NUMBER})/(snapshot\.jpg|thumbnail\.(?:jpg|webp)|plate\.jpg"
    r"|face\.webp|snapshot-clean\.webp)"
)
ENDINGS = {
    "plate.jpg": "-plate.jpg",
    "face.webp": "-face.webp",
    "snapshot-clean.webp": ".webp",
}
LABELS = {"person", "car", "motorcycle"} | files.ANIMALS
PLATE = re.compile(r"[A-Z0-9 -]{2,15}")
MAX_BYTES = 200_000
# It says every half minute that it is there, but one long clip can take minutes.
QUIET_SECONDS = 1800


def folder() -> Path:
    return files.READS


def state() -> dict[str, Any] | None:
    """What the reader says about itself, or None if this computer has none."""
    told = files.read_json(folder() / "state.json", None)
    if not isinstance(told, dict) or not files.on_nas():
        return None
    try:
        age = time.time() - float(told["at"])
        waiting = int(told.get("waiting") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    state = "stopped" if age > QUIET_SECONDS else told.get("state")
    return {"state": state, "waiting": waiting}


def _event(found: Any, camera: str) -> dict[str, Any] | None:
    """Only the parts that are needed, and only if they are what they should be."""
    try:
        data, name = found["data"], found["sub_label"]
        start, end = float(found["start_time"]), float(found["end_time"])
        if not re.fullmatch(NUMBER, found["id"]) or found["label"] not in LABELS:
            return None
        if not sources.CLIP.fullmatch(data["clip"]) or not start <= end:
            return None
        plate = data.get("recognized_license_plate")
        kept: dict[str, Any] = {"type": "object", "clip": data["clip"]}
        if plate and PLATE.fullmatch(plate):
            kept["recognized_license_plate"] = plate
            score = float(data["recognized_license_plate_score"])
            kept["recognized_license_plate_score"] = score
        return {
            "id": found["id"],
            "camera": camera,
            "label": found["label"],
            "sub_label": str(name)[:80] if name else None,
            "start_time": start,
            "end_time": end,
            "has_snapshot": found.get("has_snapshot") is True,
            "has_clip": False,
            "data": kept,
        }
    except (KeyError, TypeError, ValueError):
        return None


class ClipReads(sources.Frigate):
    """Answers the questions that Frigate would answer."""

    def events(self, after: float, **query: Any) -> list[dict[str, Any]]:
        wanted = set(query["labels"].split(",")) if query.get("labels") else LABELS
        found = []
        for path in folder().glob("done/*/*.json"):
            named = RESULT.fullmatch(path.name)
            if not named or int(named[2]) < after:
                continue
            try:
                if path.stat().st_size > MAX_BYTES:
                    continue
                events = list(json.loads(path.read_bytes())["events"])
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("Could not use %s", path.name)
                continue
            kept = (_event(one, path.parent.name) for one in events)
            found += [one for one in kept if one and one["label"] in wanted]
        return sorted(found, key=lambda one: one["start_time"])

    def clock_error(self, now: float) -> float | None:
        return None  # It is the same computer.

    def open(self, path: str, **query: Any) -> Any:
        """A picture, answered like a web server would."""
        asked = PICTURE.fullmatch(path)
        name = asked and asked[1] + ENDINGS.get(asked[2], ".jpg")
        try:
            file = (folder() / "pictures" / str(name)).open("rb")
        except FileNotFoundError:
            headers = email.message.Message()
            raise urllib.error.HTTPError(
                path, 404, "Not found", headers, None
            ) from None
        headers = email.message.Message()
        kind = "webp" if str(name).endswith(".webp") else "jpeg"
        headers["Content-Type"] = f"image/{kind}"
        return urllib.response.addinfourl(file, headers, path, 200)
