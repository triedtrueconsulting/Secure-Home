"""Save video as normal MP4 files. The picture is copied, not converted."""

import logging
import subprocess
from pathlib import Path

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
