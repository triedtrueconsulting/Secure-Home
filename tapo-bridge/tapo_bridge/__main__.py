"""Run the bridge: python -m tapo_bridge config.yml data-folder"""

import logging
import os
import signal
import sys
import threading
from functools import partial
from pathlib import Path

from .alerts import send_motion_alert
from .camera import TapoCamera
from .clips import ClipStore
from .collector import Collector
from .config import Config, ConfigError, load_config
from .discovery import ask_twice
from .live import LiveView
from .player import Player
from .server import BridgeServer
from .settings import Caretaker
from .shared import SharedCamera
from .watcher import Watcher

logger = logging.getLogger(__name__)

PORT = 8710


def make_watcher(name: str, host: str, config: Config) -> Watcher | None:
    if not config.watch_seconds:
        return None

    def on_motion() -> None:
        if config.frigate_url:
            send_motion_alert(config.frigate_url, name)

    return Watcher(name, partial(ask_twice, host), on_motion)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        config = load_config(Path(sys.argv[1]))
    except (ConfigError, OSError) as error:
        sys.exit(f"Settings problem: {error}")
    password = os.environ.get("TAPO_PASSWORD")
    if not password:
        sys.exit("Set TAPO_PASSWORD to the password of your Tapo account")

    stopping = threading.Event()
    turns = threading.Semaphore(config.clips_at_once)
    stores, players, collectors = {}, {}, {}
    caretakers, live_views = {}, {}
    for name, host in config.cameras.items():
        stores[name] = ClipStore(Path(sys.argv[2]) / name)
        players[name] = Player(
            name,
            stores[name],
            config.width,
            config.height,
            config.fps,
            stopping,
            turns,
        )
        caretakers[name] = Caretaker(name, config.settings[name])
        # One login per camera: the collector and live view take turns on it.
        camera = SharedCamera(partial(TapoCamera, host, password), caretakers[name])
        live_views[name] = LiveView(camera, config.min_battery)
        collectors[name] = Collector(
            name,
            camera.fresh,
            stores[name],
            config.poll_minutes,
            config.max_poll_minutes,
            config.min_battery,
            config.retain_days,
            stopping,
            make_watcher(name, host, config),
            config.watch_seconds,
            camera.viewed_within,
            config.max_bytes_per_camera,
        )

    server = BridgeServer(
        ("", PORT), players, collectors, stores, caretakers, live_views
    )
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_number, lambda *_: stopping.set())
    for thread in (*players.values(), *collectors.values()):
        thread.start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("Serving %s on port %s", ", ".join(players), PORT)

    stopping.wait()
    for player in players.values():
        player.join(timeout=10)


if __name__ == "__main__":
    main()
