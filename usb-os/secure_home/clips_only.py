"""Lite mode: collect Tapo clips and serve live view, without Frigate.

Unlike the full bridge it does not turn clips into a video stream, so the
processor is idle between checks: python -m secure_home.clips_only
"""

import logging
import os
import signal
import sys
import threading
from functools import partial

from tapo_bridge.__main__ import PORT, make_watcher
from tapo_bridge.camera import TapoCamera
from tapo_bridge.clips import ClipStore
from tapo_bridge.collector import Collector
from tapo_bridge.config import ConfigError, load_config
from tapo_bridge.live import LiveView
from tapo_bridge.server import BridgeServer
from tapo_bridge.settings import Caretaker
from tapo_bridge.shared import SharedCamera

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
    stores, collectors, caretakers, live_views = {}, {}, {}, {}
    for name, host in config.cameras.items():
        store = stores[name] = KeepingStore(files.CLIPS / name)
        for clip in store.pending_clips():  # left over from full mode
            store.finish(clip, None)
        caretakers[name] = Caretaker(name, config.settings[name])
        # One login per camera: the collector and live view take turns on it.
        camera = SharedCamera(partial(TapoCamera, host, password), caretakers[name])
        live_views[name] = LiveView(camera, config.min_battery)
        collectors[name] = Collector(
            name=name,
            connect=camera.fresh,
            store=store,
            poll_minutes=config.poll_minutes,
            max_poll_minutes=config.max_poll_minutes,
            min_battery=config.min_battery,
            retain_days=config.retain_days,
            max_bytes=config.max_bytes_per_camera,
            stopping=stopping,
            watcher=make_watcher(name, host, config),
            watch_seconds=config.watch_seconds,
            viewed_within=camera.viewed_within,
        )
    # Only this computer may open a live view.
    server = BridgeServer(
        ("127.0.0.1", PORT), {}, collectors, stores, caretakers, live_views
    )
    for collector in collectors.values():
        collector.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stopping.wait()


if __name__ == "__main__":
    main()
