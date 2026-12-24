"""Talk to one Tapo battery camera over the local network, using pytapo."""

import asyncio
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from pytapo import Tapo
from pytapo.media_stream.downloader import Downloader

from .clips import Clip


class DownloadError(Exception):
    """The camera answered but did not deliver a complete clip."""


class CameraBusyError(Exception):
    """The camera is serving another viewer, such as the Tapo app."""


def find_value(data: Any, key: str) -> Any:
    """Find a key at any depth, because its place differs between firmwares."""
    if isinstance(data, dict):
        if key in data:
            return data[key]
        data = list(data.values())
    if isinstance(data, list):
        for item in data:
            if (found := find_value(item, key)) is not None:
                return found
    return None


class TapoCamera:
    def __init__(self, host: str, password: str) -> None:
        # Battery models have no separate camera account. They take "admin"
        # and the password of the Tapo account that owns them.
        self._tapo = Tapo(host, "admin", password, cloudPassword=password)
        self._searched_to: date | None = None

    def battery_percent(self) -> int | None:
        value = find_value(self._tapo.getBasicInfo(), "battery_percent")
        return None if value is None else int(value)

    def clips_since(self, cursor: int) -> list[Clip]:
        """List finished recordings that started after the cursor, oldest first."""
        clips = set()
        today = datetime.now().date()
        day = datetime.fromtimestamp(cursor).date()
        if self._searched_to:
            # Every day searched keeps the camera awake longer, so skip the days
            # already seen to be empty. Yesterday may still gain a late clip.
            day = max(day, self._searched_to - timedelta(days=1))
        while day <= today:
            for item in self._tapo.getRecordings(day.strftime("%Y%m%d")):
                for recording in item.values():
                    clips.add(
                        Clip(int(recording["startTime"]), int(recording["endTime"]))
                    )
            day += timedelta(days=1)

        # The camera refuses, or cuts short, a clip it has only just closed.
        settled = (
            time.time()
            - int(self._tapo.getTimeCorrection())
            - Downloader.FRESH_RECORDING_TIME_SECONDS
        )
        new = sorted(c for c in clips if c.start > cursor)
        if not new:
            self._searched_to = today
        return [clip for clip in new if clip.end < settled]

    def download(self, clip: Clip, folder: Path) -> Path:
        path = folder / clip.filename
        path.unlink(missing_ok=True)
        # pytapo asks for this again inside its event loop, where only the
        # cached answer works.
        self._tapo.getUserID()
        action = asyncio.run(self._download(clip, path))
        if path.exists() and path.stat().st_size:
            return path
        if action == "Camera busy":
            raise CameraBusyError("The camera is in use by another viewer")
        raise DownloadError(f"Download ended with '{action}'")

    async def _download(self, clip: Clip, path: Path) -> str:
        action = "no answer"
        downloader = Downloader(
            self._tapo,
            clip.start,
            clip.end,
            int(self._tapo.getTimeCorrection()),
            outputDirectory=str(path.parent),
            fileName=path.name,
            window_size=50,
            stall_timeout=30,
        )
        async for status in downloader.download():
            action = status["currentAction"]
        return action

    def close(self) -> None:
        self._tapo.close()
