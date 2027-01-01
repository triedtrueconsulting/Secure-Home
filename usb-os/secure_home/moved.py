"""Finds a Tapo camera again when the router gives it a new address.

Only for cameras on the owner's router. On the network that the laptop makes, a camera
keeps its address. A
camera says which one it is even while it sleeps, and without a password. Another device
could pretend to be one, but it gets no password: the bridge only signs in to a camera
that has shown that it knows it.
"""

import logging
import time

from . import camera_net, cameras, files, windows

logger = logging.getLogger(__name__)

LOOK_SECONDS = 300


def run() -> None:
    while True:
        time.sleep(LOOK_SECONDS)
        try:
            look()
        except ValueError as error:  # no network, or the search did not work
            logger.info("Did not look for moved cameras: %s", error)
        # Whatever goes wrong once must not end the watching.
        except Exception:
            logger.exception("Could not look for moved cameras")


def look() -> None:
    """Note who is at each known address, and search for whoever is missing there."""
    if files.NAS_RUNS.exists():
        return  # The TrueNAS does this for its cameras.
    if files.on_nas() and files.PAUSED.exists():
        return  # The Windows PC does.
    known = {
        name: host
        for name, host in cameras.list_cameras().items()
        if not camera_net.is_inside(host)
    }
    if not known:
        return
    asked = windows.find_cameras([f"{host}/32" for host in known.values()])
    at = {one["address"]: one["id"] for one in asked if one["id"]}
    ids = files.read_json(files.CAMERA_IDS, {})
    new = {
        name: at[host]
        for name, host in known.items()
        if name not in ids and host in at and at[host] not in ids.values()
    }
    if new:
        ids |= new
        files.write_json(files.CAMERA_IDS, ids)
    missing = {
        n: host for n, host in known.items() if n in ids and at.get(host) != ids[n]
    }
    if not missing:
        return
    places: dict[str, list[str]] = {}
    for one in windows.find_cameras():
        places.setdefault(one["id"], []).append(one["address"])
    moves = {
        name: (host, places[ids[name]][0])
        for name, host in missing.items()
        # Two that say they are the same camera can't both be right.
        if len(places.get(ids[name], [])) == 1 and places[ids[name]][0] != host
    }
    for name, (old, now) in moves.items():
        logger.info("The camera %s moved from %s to %s", name, old, now)
    cameras.move(moves, files.load_settings()["mode"])
