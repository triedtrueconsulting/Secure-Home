"""The connection between the Windows program and this system.

The Windows program starts this as root and keeps it open:
wsl -d SecureHome --exec /usr/lib/secure-home/link

It reads one JSON object per line. The first says what the PC looks like, and later
ones say what has changed. It prints one line back when everything can be reached.

Windows gives this system a private address that no other computer can reach, but every
program on the PC can. So all traffic goes through one door here, and only the Windows
program knows its key, which is new each time.
"""

import asyncio
import contextlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from . import cameras, files, standby, windows

logger = logging.getLogger(__name__)

PLACES = {
    b"control": ("127.0.0.1", 8080),
    b"frigate": ("127.0.0.1", 5000),
    b"phones": ("127.0.0.1", 8790),
    # Waits there until this system asks a new camera something. See windows_wifi.py
    b"camera": ("127.0.0.1", 18791),
}
# The only port the firewall opens, in windows/engine/rootfs/etc/nftables.conf
PORT = 18790
KEY_SECONDS = 5
# Where Frigate is downloaded from. windows/app/src/link.js asks the same for Windows.
OUTSIDE = ("ghcr.io", 443)
OUTSIDE_SECONDS = 5
AGAIN_SECONDS = 600
SOON_SECONDS = 30
CHUNK = 256 * 1024
# A clock that is off by less than this is not worth a jump.
CLOCK_SECONDS = 1.0
# Tailscale gives every device an address from this range.
TAILSCALE = ipaddress.IPv4Network("100.64.0.0/10")
ZONES = Path("/usr/share/zoneinfo")
# How long Windows waits before it stops a system that nobody uses is not documented.
HOLD = ["sleep", "infinity"]


class HostError(ValueError):
    """The Windows program sent something this system can't use."""


def read_host(told: dict[str, Any]) -> dict[str, Any]:
    """Check what the Windows program says before anything uses it."""
    try:
        address = told["address"]
        if address is not None:
            address = str(ipaddress.IPv4Address(address))
        # An app from before this was added doesn't send it.
        away = told.get("away")
        if away is not None:
            away = ipaddress.IPv4Address(away)
            if away not in TAILSCALE:
                raise HostError("That is not a Tailscale address")
            away = str(away)
        networks = [ipaddress.IPv4Network(one) for one in told["networks"]]
        if any(not one.is_private or one.prefixlen < 22 for one in networks):
            raise HostError("Only small private networks can be searched")
        limits = {key: float(told[key]) for key in ("max_gb", "keep_free_gb")}
        folder = str(told["storage"])
    except (KeyError, TypeError, ValueError) as error:
        raise HostError(f"Unreadable settings: {error}") from None
    if not re.fullmatch(r"/mnt/[a-z]/[^'\n]+", folder) or ".." in folder.split("/"):
        raise HostError("The storage folder must be on a drive of this PC")
    if not 10 <= limits["max_gb"] <= 1_000_000 or not 0 <= limits["keep_free_gb"]:
        raise HostError("The storage limit is not usable")
    return {
        "address": address,
        "away": away,
        "networks": [str(one) for one in networks],
        "storage": folder,
        "max_gb": round(limits["max_gb"]),
        "keep_free_gb": round(limits["keep_free_gb"]),
    }


def set_clock(now: float) -> None:
    """After the PC slept, this system's clock can be behind."""
    if abs(time.time() - now) > CLOCK_SECONDS:
        time.clock_settime(time.CLOCK_REALTIME, now)
        logger.info("The clock was set")


def set_zone(name: str, local: Path = Path("/etc/localtime")) -> bool:
    """Use the time zone of Windows. Returns whether it changed."""
    if not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}", name):
        return False
    zone = ZONES / name
    if not zone.is_file() or local.resolve() == zone.resolve():
        return False
    temporary = local.with_name("localtime.new")
    temporary.unlink(missing_ok=True)
    temporary.symlink_to(zone)
    temporary.replace(local)
    return True


def _systemctl(*words: str) -> None:
    subprocess.run(["systemctl", "--no-block", *words], check=False)


def apply(told: dict[str, Any]) -> None:
    """Save what is new and restart only what it matters to."""
    if told.get("leaving") is True:
        # The PC goes to sleep or the app ends, so that the TrueNAS takes over.
        standby.leave()
        say(event="left")
        return
    if "lan" in told:
        standby.note_lan(told["lan"] is True)
        return
    standby.stay()
    if type(told.get("time")) in (int, float):
        set_clock(told["time"])
    if "storage" not in told:
        return
    new, old = read_host(told), windows.host()
    zone = set_zone(str(told.get("zone", "")))
    if new != old:
        windows.save_host(new)
    storage = ("storage", "max_gb", "keep_free_gb")
    moved = old is not None and any(old[key] != new[key] for key in storage)
    if zone and old is not None:
        # Programs read the time zone when they start.
        names = ["control", "phones", "incidents", "bridge", "copies"]
        _systemctl("try-restart", *(f"secure-home-{name}" for name in names))
    if moved or (zone and old is not None):
        _systemctl("restart", "secure-home-frigate")


def first_start() -> None:
    ready = files.ETC / "ready"
    if ready.exists():
        return
    files.save_settings(
        files.load_settings()
        | {
            "mode": "full",
            # The Wi-Fi watch needs an adapter that Windows can't pass on.
            "wifi": files.DEFAULT_SETTINGS["wifi"] | {"enabled": False},
        }
    )
    ready.touch()
    _systemctl("start", "secure-home.target")


def update_settings() -> None:
    # Settings that can't be read must not keep the owner from the cameras.
    try:
        cameras.bring_up_to_date()
    except Exception:
        logger.exception("Could not bring the settings up to date")


async def _pass(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
    try:
        while data := await source.read(CHUNK):
            target.write(data)
            await target.drain()
        if target.can_write_eof():
            target.write_eof()
    except OSError:
        target.close()  # one side is gone, so the other should not wait


class Door:
    def __init__(
        self, key: str, places: dict[bytes, tuple[str, int]] | None = None
    ) -> None:
        self._key = key.encode()
        self._places = places or PLACES

    async def enter(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """The first line is the key and the place, and the rest is passed on."""
        try:
            line = await asyncio.wait_for(reader.readline(), KEY_SECONDS)
            key, _, place = line.strip().partition(b" ")
            if not hmac.compare_digest(key, self._key) or place not in self._places:
                return
            there, back = await asyncio.open_connection(*self._places[place])
            try:
                await asyncio.gather(_pass(reader, back), _pass(there, writer))
            finally:
                back.close()
        except (OSError, ValueError, TimeoutError):
            pass  # not started yet, or not our program
        finally:
            writer.close()


def own_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing, only picks a route
        return probe.getsockname()[0]


def gets_out() -> bool:
    """Whether the internet can be reached. Frigate is downloaded from there."""
    try:
        with socket.create_connection(OUTSIDE, OUTSIDE_SECONDS):
            return True
    except OSError:
        return False


def watch_internet() -> None:
    """Tell the app each time it can't. A VPN or a firewall in Windows may block it."""
    while True:
        worked = gets_out()
        if not worked:
            say(event="offline")
        time.sleep(AGAIN_SECONDS if worked else SOON_SECONDS)


def say(**what: Any) -> None:
    print(json.dumps(what), flush=True)


def hold() -> None:
    """Keep this system running if the Windows program stops for a moment.

    Windows ends a system once no program started from outside is left in it.
    """
    subprocess.run(["pkill", "-xf", " ".join(HOLD)], check=False)
    subprocess.Popen(
        HOLD,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


async def run() -> None:
    loop = asyncio.get_running_loop()
    lines = asyncio.StreamReader()
    await loop.connect_read_pipe(
        lambda: asyncio.StreamReaderProtocol(lines), sys.stdin.buffer
    )
    key = secrets.token_urlsafe(32)
    server = None
    while line := await lines.readline():
        try:
            told = json.loads(line)
            await asyncio.to_thread(apply, told)
        except ValueError as error:
            say(event="problem", text=str(error))
            continue
        if server is None and windows.host():
            await asyncio.to_thread(first_start)
            await asyncio.to_thread(update_settings)
            try:
                address = own_address()
            except OSError:  # Windows gave this system no network
                address = None
            server = await asyncio.start_server(
                Door(key).enter, address or "127.0.0.1", PORT
            )
            say(event="ready", address=address, port=PORT, key=key)
            threading.Thread(target=watch_internet, daemon=True).start()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    os.umask(0o022)
    hold()
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())


if __name__ == "__main__":
    main()
