"""What the other parts of the app share with the page: clip copies, plates and faces.

They run in containers of their own and leave a small file each in a shared folder. The
page only reads the copies. Adding one takes the laptop's key, see copies/receiver.py.
"""

import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

import center

SHARED = Path("/shared")
COPIES = Path("/copies")
REPORTS = "Incident reports"
DAY = re.compile(r"\d{4}-\d\d-\d\d")
SAVED = re.compile(
    rf"(?P<camera>[A-Za-z0-9_][A-Za-z0-9_-]*|{REPORTS})/(?P<day>\d{{4}}-\d\d-\d\d)/"
    r"\d{4}-\d\d-\d\d (?P<start>\d\d-\d\d-\d\d) to \d\d-\d\d-\d\d "
    r"(?P<name>[A-Za-z0-9_-]+)(?: \(\d+\))?\.(?P<kind>mp4|zip)"
)
# Both write theirs again at least every 5 minutes.
FRESH_SECONDS = 900


def tell_address(address: str | None) -> None:
    """For the app that reads plates and faces, so that nobody has to type it there."""
    if SHARED.is_dir():
        center.write_json(SHARED / "laptop.json", {"address": address})


def shared(name: str) -> dict[str, Any] | None:
    """What another part said, unless that is old."""
    path = SHARED / f"{name}.json"
    try:
        fresh = abs(time.time() - path.stat().st_mtime) < FRESH_SECONDS
    except OSError:
        return None
    data = center.read_json(path, None) if fresh else None
    return data if isinstance(data, dict) else None


def view() -> dict[str, Any]:
    return {"copies": shared("copies"), "plates": shared("plates")}


def days() -> list[str]:
    """The days with copies, newest first."""
    found = {path.name for path in COPIES.glob("*/*") if DAY.fullmatch(path.name)}
    return sorted(found, reverse=True)


def saved(day: str) -> list[dict[str, Any]]:
    """The copies of one day, newest first."""
    if not DAY.fullmatch(day):
        raise center.Refused(404, "Not found")
    found = []
    for path in COPIES.glob(f"*/{day}/*"):
        relative = path.relative_to(COPIES).as_posix()
        if match := SAVED.fullmatch(relative):
            found.append(
                {
                    "camera": match["name"],
                    # In the time of the laptop, as in the name of the file
                    "time": match["start"].replace("-", ":")[:5],
                    "report": match["kind"] == "zip",
                    "address": f"/copies/{urllib.parse.quote(relative)}",
                    "name": path.name,
                }
            )
    return sorted(found, key=lambda one: one["name"], reverse=True)


def saved_file(address: str) -> Path:
    """The file under an address that saved() gave."""
    relative = urllib.parse.unquote(address.removeprefix("/copies/"))
    path = COPIES / relative
    if not SAVED.fullmatch(relative) or path.is_symlink() or not path.is_file():
        raise center.Refused(404, "That copy no longer exists")
    return path
