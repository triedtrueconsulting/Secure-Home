"""Get what the TrueNAS recorded while this PC was off: python -m secure_home.standby_clips

The bridge then plays it to Frigate like its own clips, so that people, vehicles, plates
and faces in it are found. Runs without administrator rights.
"""

import logging
import sys
import time

from tapo_bridge.clips import ClipStore
from tapo_bridge.config import ConfigError, load_config

from . import files
from .nas_cameras import NasError, fetch_clips
from .standby import connection

# Frigate looks at them in real time, which takes long after a holiday.
DAYS = 7


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    link = connection()
    if not link:
        return
    try:
        config = load_config(files.TAPO_CONFIG)
    except (ConfigError, OSError) as error:
        sys.exit(f"Settings problem: {error}")
    stores = {
        name: ClipStore(files.CLIPS / name, config.show_at_once)
        for name in config.cameras
    }
    since = time.time() - min(config.retain_days, DAYS) * 86400
    try:
        fetch_clips(
            stores, config.max_bytes_per_camera, config.retain_days, link, since
        )
    except NasError as error:
        sys.exit(f"No clips from the TrueNAS: {error}")


if __name__ == "__main__":
    main()
