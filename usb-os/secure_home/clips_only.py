"""Lite mode: collect Tapo clips and serve live view, without Frigate.

Unlike the full bridge it does not turn clips into a video stream, so the
processor is idle between checks: python -m secure_home.clips_only
"""

import logging
import os
import signal
import sys
import threading

from tapo_bridge.__main__ import PORT, make_server, set_up_camera
from tapo_bridge.clips import ClipStore
from tapo_bridge.config import ConfigError, load_config
from tapo_bridge.motion import MotionBoard
from tapo_bridge.traffic import WifiTraffic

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
    board = MotionBoard()
    traffic = WifiTraffic()
    stores, parts = {}, {}
    for name in config.cameras:
        store = stores[name] = KeepingStore(files.CLIPS / name)
        for clip in store.pending_clips():  # left over from full mode
            store.finish(clip, None)
        parts[name] = set_up_camera(
            name, config, password, store, board, traffic, stopping
        )
    # Only this computer may open a live view.
    server = make_server(("127.0.0.1", PORT), {}, stores, parts, board)
    for one in parts.values():
        one.collector.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stopping.wait()


if __name__ == "__main__":
    main()
