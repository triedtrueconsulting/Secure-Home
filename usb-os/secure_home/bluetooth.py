"""The Bluetooth sensor service. Run with: python3 -m secure_home.bluetooth"""

import json
import logging
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import bluetooth_store as store
from .bluetooth_hci import AdapterError, Listener, close_adapter, open_adapter
from .bluetooth_remote import RemoteSensors
from .bluetooth_tracker import Tracker

log = logging.getLogger("bluetooth")

RETRY_SECONDS = 60
PURGE_SECONDS = 3600
CAMERA_WAIT = 30  # give Frigate time to file its event
CAMERA_GIVE_UP = 900
CAMERA_MARGIN = 120
CAMERA_LABELS = "person,car,truck,motorcycle,bicycle"


class Stop(Exception):
    pass


def _stop(*_):
    raise Stop


def nearest_camera_event(url: str, started: float, ended: float) -> dict | None:
    query = urllib.parse.urlencode(
        {
            "after": started - CAMERA_MARGIN,
            "before": ended + CAMERA_MARGIN,
            "labels": CAMERA_LABELS,
            "limit": 50,
        }
    )
    with urllib.request.urlopen(f"{url}/api/events?{query}", timeout=2) as response:
        events = json.load(response)
    return min(events, key=lambda e: abs(e["start_time"] - started), default=None)


def link_cameras(database, url: str, now: float) -> None:
    """Note the closest camera event beside one finished unknown sighting."""
    row = database.execute(
        "SELECT id, started, ended FROM events WHERE camera_checked = 0"
        " AND kind IN ('unknown', 'private') AND ended < ? ORDER BY id LIMIT 1",
        (now - CAMERA_WAIT,),
    ).fetchone()
    if row is None:
        return
    found = None
    if url:
        try:
            found = nearest_camera_event(url, row["started"], row["ended"])
        except (OSError, ValueError, KeyError, TypeError) as error:
            if now - row["ended"] < CAMERA_GIVE_UP:
                log.debug("Frigate not answering yet: %s", error)
                return
    database.execute(
        "UPDATE events SET camera_checked = 1, camera = ?, camera_event = ?"
        " WHERE id = ?",
        (found and found.get("camera"), found and found.get("id"), row["id"]),
    )


class Radio:
    """The netbook's own Bluetooth. The small sensors keep working if it fails."""

    def __init__(self, settings: dict):
        self.settings = settings
        self.sock = None
        self.listener = None
        self.problem = None
        self.retry = 0.0

    def listen(self, seconds: float) -> list | None:
        """Listen for one window, or wait it out and return None."""
        try:
            if self.listener is None:
                if time.monotonic() < self.retry:
                    time.sleep(seconds)
                    return None
                self.sock = open_adapter(self.settings["adapter"])
                self.listener = Listener(self.sock, self.settings["duty"])
                log.info("Listening")
            reports = self.listener.listen(seconds)
            self.problem = None
            return reports
        except AdapterError as error:
            if error.state != self.problem:
                log.error("%s", error)
            self.close()
            self.problem = error.state
            self.retry = time.monotonic() + RETRY_SECONDS
            time.sleep(seconds)
            return None

    def close(self) -> None:
        if self.sock:
            close_adapter(self.sock, self.settings["adapter"])
        self.sock = self.listener = None


def watch(database, settings: dict, radio, remote) -> None:
    zones = [s["zone"] for s in settings["sensors"]]
    if len({settings["zone"], *zones}) != len(zones) + 1:
        raise ValueError("Every sensor needs its own zone name")
    tracker = Tracker(database, settings, [settings["zone"], *zones], time.monotonic())
    next_camera = 0.0
    next_purge = 0.0
    try:
        while True:
            reports = radio.listen(settings["window_seconds"])
            heard = remote.read() if remote else {}
            if reports is not None:
                heard[settings["zone"]] = reports
            now, wall = time.monotonic(), time.time()
            tracker.window(heard, now, wall)
            state = tracker.state(now) | {"updated": wall, "problem": radio.problem}
            store.write_state(state)
            if now >= next_camera:
                link_cameras(database, settings["frigate_url"], wall)
                next_camera = now + 30
            if now >= next_purge:
                store.purge(database, wall, settings["keep_days"])
                next_purge = now + PURGE_SECONDS
    finally:
        tracker.stop(time.monotonic(), time.time())


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    settings = store.settings()
    database = store.connect()
    remote = RemoteSensors(settings["sensors"]) if settings["sensors"] else None
    radio = Radio(settings)
    try:
        watch(database, settings, radio, remote)
    except Stop:
        pass
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
