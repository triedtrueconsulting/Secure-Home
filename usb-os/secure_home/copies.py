"""Copies this laptop's Tapo clips and incident reports to a TrueNAS.

python3 -m secure_home.copies
"""

import json
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import alerts, clip_copies, files, silent

logger = logging.getLogger(__name__)

SERVICE = "secure-home-copies"
CONNECTION = files.ETC / "copies.json"
# Which clips have been copied. Kept over a restart.
COPIED = files.STATE.with_name("secure-home-copies") / "copied.json"
# What reports.py writes for each incident
REPORTS = files.STATE.with_name("secure-home-incidents") / "reports"
# In memory, so that it doesn't wear out the drive
NOW = Path("/run/secure-home-copies/status.json")

# When it starts and ends. A third number, if there is one, is the clock's error.
CLIP_NAME = re.compile(r"(\d+)-(\d+)(?:[+-]\d+)?\.mp4")
# When the incident started and ended, its number, and a code for this version of it
REPORT_NAME = re.compile(r"(\d+)-(\d+)-(\d+)-[0-9a-f]{12}\.zip")


# Used by the control center, which has administrator rights


def connect(body: dict[str, Any]) -> None:
    address, code = str(body.get("host", "")), str(body.get("code", ""))
    connection = clip_copies.connect(address, code)
    files.write_text(CONNECTION, json.dumps(connection), 0o640)
    shutil.chown(CONNECTION, group="secure-home")
    _service("restart")


def disconnect(_body: dict[str, Any]) -> None:
    CONNECTION.unlink(missing_ok=True)
    _service("stop")


def _service(action: str) -> None:
    subprocess.run(["systemctl", "--no-block", action, SERVICE], check=True)


def view() -> dict[str, Any]:
    """How copying goes. The host is None if no TrueNAS is connected."""
    connection = files.read_json(CONNECTION, None)
    if not connection:
        return {"host": None}
    now = files.read_json(NOW, {})
    if now.get("since") != connection["since"]:
        now = {}  # from before it was connected again
    age = time.time() - now.get("time", connection["since"])
    if age > 3 * clip_copies.STATUS_SECONDS + clip_copies.TIMEOUT_SECONDS:
        now["problem"] = "Copying has stopped. Restart this computer"
    names = ("problem", "waiting", "copied_at", "missed", "refused", "there", "mbps")
    names += ("reports",)
    return {"host": connection["host"]} | {name: now.get(name) for name in names}


# The service itself


class BridgeClips:
    """The clips that the Tapo bridge saves, and the incident reports.

    An id is camera/file name. A report has nothing in the camera's place.
    """

    def __init__(self) -> None:
        self._folders: dict[Path, tuple[int, set[str]]] = {}

    def ids(self) -> set[str]:
        found: set[str] = set()
        # Clips that came from the TrueNAS don't need a copy there.
        own = [] if files.NAS_RUNS.exists() else files.CLIPS.glob("*/")
        for camera in own:
            # A clip moves from the first to the second. In this order, it is seen
            # even if that happens in between.
            for folder in (camera / "pending", camera / "played"):
                found |= self._names(camera.name, folder)
        return found | self._names("", REPORTS, REPORT_NAME)

    @staticmethod
    def is_report(clip: str) -> bool:
        return clip.startswith("/")

    def _names(
        self, camera: str, folder: Path, name: re.Pattern[str] = CLIP_NAME
    ) -> set[str]:
        """The clips in a folder. It is only read again after something changed."""
        try:
            changed = folder.stat().st_mtime_ns
            known = self._folders.get(folder)
            if known and known[0] == changed:
                return known[1]
            names = {
                f"{camera}/{found}"
                for found in os.listdir(folder)
                if name.fullmatch(found)
            }
        except (FileNotFoundError, PermissionError):
            return set()
        # A second change within the clock's precision would go unnoticed.
        if time.time_ns() - changed > 10**9:
            self._folders[folder] = (changed, names)
        return names

    def find(self, clip: str) -> clip_copies.Clip | None:
        camera, name = clip.split("/")
        if self.is_report(clip):
            start, end, number = map(int, REPORT_NAME.fullmatch(name).groups())
            path, label = REPORTS / name, f"incident-{number}"
            return clip_copies.Clip(path, label, start, end, report=True)
        for folder in ("pending", "played"):
            path = files.CLIPS / camera / folder / name
            if path.exists():
                start, end = map(int, CLIP_NAME.fullmatch(name).groups())
                return clip_copies.Clip(path, camera, start, end)
        return None

    def newest(self, clips: set[str]) -> str:
        return max(clips, key=lambda clip: clip.split("/")[1])


def tell(title: str, text: str, sound: bool) -> bool:
    # Nobody can do much about it at night, and the screen shows it anyway.
    if silent.get() or alerts.night(time.time()):
        return False
    alerts.send(title, text, quiet=not sound)
    return True


def report(status: dict[str, Any]) -> None:
    try:
        files.write_json(NOW, status)
    except OSError as error:
        logger.warning("Could not save the state of copying: %s", error)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    connection = files.read_json(CONNECTION, None)
    if connection:
        clip_copies.Copier(connection, BridgeClips(), COPIED, report, tell).run()


if __name__ == "__main__":
    main()
