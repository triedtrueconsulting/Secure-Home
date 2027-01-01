"""Gives the TrueNAS the names it needs to read plates and faces like this PC.

Only what the owner added here: the names of known plates, and the photos in Frigate's
face library. The TrueNAS keeps a copy, which follows every change, also a deletion.
"""

import base64
import hashlib
import json
import logging
import re
from typing import Any

from . import files, windows
from .incidents_store import FOLDER, Store
from .nas_cameras import NasError, ask

logger = logging.getLogger(__name__)

FACES = files.DATA / "recordings" / "clips" / "faces"
FILE = re.compile(r"[\w][\w.+-]{0,150}\.(?:webp|png|jpe?g)")
MAX_PEOPLE = 50
# More photos than this of one person don't make it more certain.
MAX_PHOTOS = 30
MAX_PHOTO_BYTES = 700_000
SEND_SECONDS = 20


def usable(name: str) -> bool:
    """A name that is safe as the name of a folder there too."""
    return 0 < len(name) <= 60 and name.isprintable() and not set(name) & set("/\\")


def _faces() -> dict[str, dict[str, int]]:
    found = {}
    try:
        people = sorted(one for one in FACES.iterdir() if one.is_dir())
    except OSError:
        return {}
    for person in people:
        # "train" holds people that Frigate saw and nobody named.
        if person.name == "train" or person.name[0] == "." or not usable(person.name):
            continue
        sizes = {
            photo.name: photo.stat().st_size
            for photo in sorted(person.iterdir())
            if FILE.fullmatch(photo.name) and photo.is_file()
        }
        fitting = [item for item in sizes.items() if 0 < item[1] <= MAX_PHOTO_BYTES]
        if fitting:
            found[person.name] = dict(fitting[-MAX_PHOTOS:])
    return dict(list(found.items())[:MAX_PEOPLE])


def _plates(config: Any) -> dict[str, list[str]]:
    known = (config.get("lpr") or {}).get("known_plates") or {}
    found = {str(name): [str(one) for one in plates] for name, plates in known.items()}
    if (FOLDER / "incidents.db").exists():
        with Store() as store:
            for row in store.database.execute(
                "SELECT plate, name FROM plates WHERE known = 1 AND name != ''"
            ):
                found.setdefault(row["name"], []).append(re.escape(row["plate"]))
    return found


def what_is_known() -> dict[str, Any]:
    _, config = windows.load_frigate()
    on = windows.ai()
    known = {
        "read_plates": on["plates"],
        "name_faces": on["faces"],
        "plates": _plates(config),
        "faces": _faces() if on["faces"] else {},
    }
    text = json.dumps(known, sort_keys=True).encode()
    return known | {"digest": hashlib.sha256(text).hexdigest()}


def send(link: dict[str, Any], known: dict[str, Any]) -> None:
    """The list, then each photo that is not there yet, then the list once more."""
    missing = ask(link, "/v1/standby/known", known, SEND_SECONDS).get("need") or []
    for name, file in missing:
        if file not in known["faces"].get(name, {}):
            continue
        try:
            photo = (FACES / name / file).read_bytes()
        except OSError:
            return  # It was just deleted, so the list is a new one next time.
        data = base64.b64encode(photo).decode()
        one = {"name": name, "file": file, "photo": data}
        ask(link, "/v1/standby/known", one, SEND_SECONDS)
    if missing:
        ask(link, "/v1/standby/known", known, SEND_SECONDS)


class Sender:
    """Notices changes without looking at everything every few seconds."""

    LOOK_EVERY = 12

    def __init__(self) -> None:
        self._rounds = 0
        self.known: dict[str, Any] | None = None

    def digest(self) -> str | None:
        if self._rounds % self.LOOK_EVERY == 0:
            try:
                self.known = what_is_known()
            # Names must never stop the renewing of the permit, which calls this.
            except Exception:
                logger.exception("Could not read the known plates and faces")
                self.known = None
        self._rounds += 1
        return self.known and self.known["digest"]

    def send(self, link: dict[str, Any], known: dict[str, Any]) -> None:
        try:
            send(link, known)
        except NasError as error:
            logger.warning("The TrueNAS did not take the plates and faces: %s", error)
