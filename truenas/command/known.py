"""The plates and faces that the owner named on the Windows PC, for the reader here.

Written into a volume that the reader can only read. See usb-os/secure_home/standby_known.py
for the other side and truenas/reader/read.py for what it is used for.
"""

import base64
import contextlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import center

KNOWN = Path("/known")
MAX_BODY = 1_000_000
FILE = re.compile(r"[\w][\w.+-]{0,150}\.(?:webp|png|jpe?g)")
MAX_PEOPLE = 50
MAX_PHOTOS = 30


def prepare() -> None:
    with contextlib.suppress(OSError):  # an app from before this was added
        (KNOWN / "faces").mkdir(exist_ok=True)


def digest() -> str | None:
    return center.read_json(KNOWN / "known.json", {}).get("digest")


def usable(name: Any) -> bool:
    return (
        isinstance(name, str)
        and 0 < len(name) <= 60
        and name.isprintable()
        and not set(name) & set("/\\")
        and name[0] != "."
    )


def take(body: dict[str, Any]) -> dict[str, Any]:
    """Either the whole list, or one photo."""
    if "photo" in body:
        _take_photo(body)
        return {}
    faces, plates = body.get("faces"), body.get("plates")
    if (
        not isinstance(faces, dict)
        or not isinstance(plates, dict)
        or len(faces) > MAX_PEOPLE
        or not all(usable(name) and isinstance(f, dict) for name, f in faces.items())
        or any(
            len(f) > MAX_PHOTOS or not all(map(FILE.fullmatch, f))
            for f in faces.values()
        )
        or not all(isinstance(p, list) for p in plates.values())
    ):
        raise center.Refused(400, "That is not readable")
    need = []
    for folder in (KNOWN / "faces").iterdir():
        if folder.name not in faces:
            shutil.rmtree(folder)
    for name, photos in faces.items():
        folder = KNOWN / "faces" / name
        folder.mkdir(exist_ok=True)
        for path in folder.iterdir():
            if path.name not in photos:
                path.unlink()
        for file, size in photos.items():
            path = folder / file
            if not path.exists() or path.stat().st_size != size:
                need.append([name, file])
    if not need:
        kept = {
            "plates": {str(n): [str(one) for one in p] for n, p in plates.items()},
            "read_plates": body.get("read_plates") is not False,
            "name_faces": body.get("name_faces") is not False,
            "digest": str(body.get("digest")),
        }
        center.write_json(KNOWN / "known.json", kept)
    return {"need": need}


def _take_photo(body: dict[str, Any]) -> None:
    name, file = body.get("name"), body.get("file")
    folder = KNOWN / "faces" / name if usable(name) else None
    # Only for somebody on the list that was sent before
    if not folder or not folder.is_dir() or not FILE.fullmatch(str(file)):
        raise center.Refused(400, "That is not readable")
    try:
        photo = base64.b64decode(body["photo"], validate=True)
    except (ValueError, TypeError) as error:
        raise center.Refused(400, "That is not readable") from error
    temporary = KNOWN / "photo.tmp"
    temporary.write_bytes(photo)
    temporary.replace(folder / file)


def read_large(handler: Any) -> dict[str, Any]:
    """Like _read_body, for more. Call it only after the token was checked."""
    length = handler.headers.get("Content-Length", "")
    if not re.fullmatch(r"\d{1,7}", length) or int(length) > MAX_BODY:
        handler.close_connection = True
        raise center.Refused(400, "That is not readable")
    try:
        body = json.loads(handler.rfile.read(int(length)))
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise center.Refused(400, "That is not readable")
    return body
