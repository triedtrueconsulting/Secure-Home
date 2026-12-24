"""Lite mode: collect Tapo clips and keep them for viewing, without Frigate.

Unlike the full bridge it does not turn clips into a video stream, so the
processor is idle between checks: python -m secure_home.clips_only
"""

import logging
import os
import signal
import sys
import threading
from functools import partial

from tapo_bridge.camera import TapoCamera
from tapo_bridge.clips import ClipStore
from tapo_bridge.collector import Collector
from tapo_bridge.config import ConfigError, load_config

from . import files


class KeepingStore(ClipStore):
    """Files a clip as finished right away, so the bridge's clean-up applies to it."""

    def add(self, downloaded, clip) -> None:
        super().add(downloaded, clip)
        self.finish(clip, None)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config = load_config(files.TAPO_CONFIG)
    except (ConfigError, OSError) as error:
        sys.exit(f"Settings problem: {error}")
    password = os.environ["TAPO_PASSWORD"]
    stopping = threading.Event()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_number, lambda *_: stopping.set())
    for name, host in config.cameras.items():
        store = KeepingStore(files.CLIPS / name)
        for clip in store.pending_clips():  # left over from full mode
            store.finish(clip, None)
        Collector(
            name,
            partial(TapoCamera, host, password),
            store,
            config.poll_minutes,
            config.min_battery,
            config.retain_days,
            stopping,
        ).start()
    stopping.wait()


if __name__ == "__main__":
    main()
