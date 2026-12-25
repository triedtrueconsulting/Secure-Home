"""Save video as normal MP4 files. The picture is copied, not converted."""

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def save(source: Path, target: Path, skip: int = 0, seconds: int | None = None) -> bool:
    """Copy a video, or the part of it after skip that lasts this many seconds."""
    result = subprocess.run(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y"]
        + (["-ss", str(skip)] if skip else [])
        + ["-i", str(source)]
        + (["-t", str(seconds)] if seconds else [])
        + ["-map", "0:v:0", "-c", "copy", "-movflags", "+faststart", str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        return True
    logger.warning("Could not save %s: %s", target.name, result.stderr.strip()[-200:])
    target.unlink(missing_ok=True)
    return False


def describe(video: Path) -> dict[str, Any] | None:
    """The size of a video's picture, and how much data a minute of it takes."""
    command = ["ffprobe", "-loglevel", "error", "-select_streams", "v:0"]
    command += ["-show_entries", "stream=width,height:format=duration,size"]
    command += ["-of", "json", str(video)]
    # Only for information, so nothing here may keep a recording from being filed.
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
        found = json.loads(result.stdout)
        [picture], file = found["streams"], found["format"]
        megabytes = int(file["size"]) / 1e6
        return {
            "width": picture["width"],
            "height": picture["height"],
            "mb_per_minute": round(megabytes / float(file["duration"]) * 60, 1),
        }
    except (
        KeyError,
        OSError,
        ValueError,
        ZeroDivisionError,
        subprocess.TimeoutExpired,
    ):
        return None
