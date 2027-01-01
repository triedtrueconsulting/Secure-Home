"""Run the bridge: python -m tapo_bridge config.yml data-folder"""

import logging
import os
import signal
import sys
import threading
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from . import permit
from .alerts import send_motion_alert
from .camera import TapoCamera
from .clips import ClipStore
from .collector import Collector
from .config import Config, ConfigError, load_config
from .discovery import ask_twice
from .live import LiveView
from .motion import MotionBoard, motion_handler
from .player import Player
from .server import BridgeServer
from .settings import Caretaker
from .shared import SharedCamera
from .speaker import Speaker
from .traffic import WifiTraffic
from .transfers import Transfers
from .watcher import Watcher

logger = logging.getLogger(__name__)

PORT = 8710
# No use of a camera takes this long. Live video ends after 2 minutes.
STUCK_SECONDS = 900
STUCK_LOOK_SECONDS = 30


@dataclass(frozen=True)
class CameraParts:
    caretaker: Caretaker
    live_view: LiveView
    collector: Collector
    speaker: Speaker
    transfers: Transfers
    camera: SharedCamera


def connect(host: str, password: str) -> TapoCamera:
    permit.check()
    return TapoCamera.reach(host, password)


def set_up_camera(
    name: str,
    config: Config,
    password: str,
    store: ClipStore,
    board: MotionBoard,
    traffic: WifiTraffic,
    stopping: threading.Event,
) -> CameraParts:
    host = config.cameras[name]
    caretaker = Caretaker(name, config.settings[name])
    # One login per camera: the collector and live video take turns on it.
    camera = SharedCamera(partial(connect, host, password), caretaker)
    live_view = LiveView(
        camera,
        config.min_battery,
        store,
        config.record_seconds,
        config.max_bytes_per_camera,
        camera.check_after_recording,
        partial(board.post, name),
        config.quality[name],
    )

    def battery_seen(level: int) -> None:
        camera.battery = level

    watcher = None
    if config.watch_seconds:
        alert = None
        if config.frigate_url:
            alert = partial(send_motion_alert, config.frigate_url, name)
        watcher = Watcher(
            name,
            partial(ask_twice, host),
            motion_handler(name, live_view.record, board, alert),
            partial(traffic.packets, host),
            battery_seen,
        )
    collector = Collector(
        name=name,
        connect=camera.fresh,
        store=store,
        poll_minutes=config.poll_minutes,
        max_poll_minutes=config.max_poll_minutes,
        min_battery=config.min_battery,
        retain_days=config.retain_days,
        stopping=stopping,
        watcher=watcher,
        watch_seconds=config.watch_seconds,
        last_viewed=camera.last_viewed,
        max_bytes=config.max_bytes_per_camera,
        has_card=camera.has_card,
        host=host,
    )
    speaker = Speaker(camera, config.min_battery)
    return CameraParts(
        caretaker, live_view, collector, speaker, camera.transfers, camera
    )


def make_server(
    address: tuple[str, int],
    players: dict[str, Player],
    stores: dict[str, ClipStore],
    parts: dict[str, CameraParts],
    board: MotionBoard,
) -> BridgeServer:
    return BridgeServer(
        address,
        players,
        {name: one.collector for name, one in parts.items()},
        stores,
        {name: one.caretaker for name, one in parts.items()},
        {name: one.live_view for name, one in parts.items()},
        board,
        {name: one.speaker for name, one in parts.items()},
        {name: one.transfers for name, one in parts.items()},
    )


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

    given = permit.is_given()
    permit.end_when_changed(given)
    stopping = threading.Event()
    turns = threading.Semaphore(config.clips_at_once)
    board = MotionBoard()
    traffic = WifiTraffic()
    stores, players, parts = {}, {}, {}
    for name in config.cameras:
        stores[name] = ClipStore(Path(sys.argv[2]) / name, config.show_at_once)
        parts[name] = set_up_camera(
            name, config, password, stores[name], board, traffic, stopping
        )
        players[name] = Player(
            name,
            stores[name],
            config.width,
            config.height,
            config.fps,
            stopping,
            turns,
            parts[name].live_view,
        )

    server = make_server(("", PORT), players, stores, parts, board)
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_number, lambda *_: stopping.set())
    for player in players.values():
        player.start()
    if given:
        for one in parts.values():
            one.collector.start()
    else:
        logger.info("%s. Only saved clips are played", permit.OTHER)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger.info("Serving %s on port %s", ", ".join(players), PORT)

    while not stopping.wait(STUCK_LOOK_SECONDS):
        for name, one in parts.items():
            if one.camera.stuck_seconds() > STUCK_SECONDS:
                # Everything else for this camera waits for it, and would for ever.
                logger.error("%s: a connection hangs, starting over", name)
                logging.shutdown()
                os._exit(1)  # systemd or Docker starts the bridge again
    for player in players.values():
        player.join(timeout=10)


if __name__ == "__main__":
    main()
