"""Hear a camera wake up from its own Wi-Fi traffic, at no cost to its battery.

Works when this computer makes the cameras' Wi-Fi network. A sleeping camera sends
next to nothing. When it wakes up it starts talking right away.
"""

import re
import subprocess
import threading
import time
from pathlib import Path

NEIGHBORS = Path("/proc/net/arp")
NETWORK_CARDS = Path("/sys/class/net")
# All cameras are in one listing, so they can share it.
LISTING_VALID_SECONDS = 0.5


class WifiTraffic:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listings: dict[str, tuple[float, str]] = {}

    def packets(self, host: str) -> int | None:
        """How many packets the camera has sent since it joined, if known.

        Not known for a camera on any network that this computer does not make.
        """
        for line in NEIGHBORS.read_text().splitlines()[1:]:
            address, _type, _flags, hardware, _mask, card = line.split()
            if address == host:
                return counts(self._stations(card)).get(hardware.lower())
        return None

    def _stations(self, card: str) -> str:
        with self._lock:
            now = time.monotonic()
            listed_at, listing = self._listings.get(card, (None, ""))
            if listed_at is None or now - listed_at > LISTING_VALID_SECONDS:
                listing = list_stations(card)
                self._listings[card] = now, listing
            return listing


def list_stations(card: str) -> str:
    if not (NETWORK_CARDS / card / "phy80211").exists():
        return ""
    try:
        return subprocess.run(
            ["iw", "dev", card, "station", "dump"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def counts(listing: str) -> dict[str, int]:
    found = {}
    for part in re.split(r"^Station ", listing, flags=re.MULTILINE)[1:]:
        if packets := re.search(r"^\s*rx packets:\s+(\d+)", part, re.MULTILINE):
            found[part.split()[0].lower()] = int(packets[1])
    return found
