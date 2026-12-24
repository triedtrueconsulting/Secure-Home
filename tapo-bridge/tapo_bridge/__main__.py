"""Run the bridge: python -m tapo_bridge config.yml data-folder"""

import logging
import os
import signal
import sys
import threading
from functools import partial
from pathlib import Path

from .camera import TapoCamera
from .clips import ClipStore
from .collector import Collector
from .config import ConfigError, load_config
from .player import Player
from .server import BridgeServer

logger = logging.getLogger(__name__)

PORT = 8710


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
    stores, players, collectors = {}, {}, {}
    for name, host in config.cameras.items():
        stores[name] = ClipStore(Path(sys.argv[2]) / name)
        players[name] = Player(
            name, stores[name], config.width, config.height, config.fps, stopping
        )
        collectors[name] = Collector(
            name,
            partial(TapoCamera, host, password),
            stores[name],
            config.poll_minutes,
            config.max_poll_minutes,
            config.min_battery,
            config.retain_days,
            stopping,
        )

    server = BridgeServer(("", PORT), players, collectors, stores)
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
