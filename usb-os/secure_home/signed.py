"""Tell a genuine Secure-Home version from a changed or faked one, on any computer.

Every version comes with a list of its files, manifest.json, and a signature of that
list, manifest.sig. Only the owner's private key can make the signature. Each file is
then checked against the list while it is copied. The private key is never in this
repository or on a computer that runs Secure-Home.

Make the list and signature when building:

    python3 -m secure_home.signed <private-key.pem> <folder> <details.json>

The details need "product", "version" and "build", a number that grows with each version.
"""

import hashlib
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

MANIFEST, SIGNATURE = "manifest.json", "manifest.sig"
KEY = Path(__file__).parent / "update-key.pem"
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
MAX_MANIFEST_BYTES = 64 * 1024
CHUNK = 1024 * 1024


class UpdateError(ValueError):
    """Why this can't be installed, to show on the screen."""


def read_manifest(folder: Path, product: str) -> dict[str, Any]:
    """The list of files, only if it was signed with Secure-Home's own key."""
    try:
        with (folder / MANIFEST).open("rb") as file:
            text = file.read(MAX_MANIFEST_BYTES)
        with (folder / SIGNATURE).open("rb") as file:
            signature = file.read(1024)
    except OSError:
        raise UpdateError("This version can't be used for updates") from None
    public = serialization.load_pem_public_key(KEY.read_bytes())
    assert isinstance(public, Ed25519PublicKey)
    try:
        public.verify(signature, text)
    except InvalidSignature:
        raise UpdateError("This is not a genuine Secure-Home version") from None
    manifest = json.loads(text)
    # One key signs the versions for every kind of computer.
    if manifest["product"] != product:
        raise UpdateError("This version is for a different kind of computer")
    if not all(FILE_NAME.fullmatch(name) for name in manifest["files"]):
        raise UpdateError("This version can't be used for updates")
    return manifest


def check_newer(manifest: dict[str, Any], installed_build: int) -> None:
    """Old versions have a valid signature too, and old faults."""
    if manifest["build"] == installed_build:
        raise UpdateError("This version is already installed")
    if manifest["build"] < installed_build:
        raise UpdateError("This version is older than the installed one")


def copy_checked(
    source: Path,
    target: Path,
    wanted: dict[str, Any],
    progress: Callable[[int], None] = lambda done: None,
) -> None:
    """Copy a file, and check exactly what was copied. Use only the copy afterwards."""
    digest, done = hashlib.sha256(), 0
    try:
        with source.open("rb") as reading:
            with target.open("wb") as writing:
                while done <= wanted["size"] and (chunk := reading.read(CHUNK)):
                    digest.update(chunk)
                    writing.write(chunk)
                    done += len(chunk)
                    progress(done)
                writing.flush()
                os.fsync(writing.fileno())
        if done != wanted["size"] or digest.hexdigest() != wanted["sha256"]:
            raise UpdateError("The files are damaged. Copy the new version again")
    except OSError as error:
        target.unlink(missing_ok=True)
        raise UpdateError(f"Copying stopped: {error.strerror}") from None
    except UpdateError:
        target.unlink()
        raise


def sign(private_key: Path, folder: Path, details: dict[str, Any]) -> None:
    """List every file in the folder and sign the list."""
    key = serialization.load_pem_private_key(private_key.read_bytes(), None)
    assert isinstance(key, Ed25519PrivateKey)
    listed = {}
    for path in sorted(folder.iterdir()):
        if path.name in (MANIFEST, SIGNATURE):
            continue
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        listed[path.name] = {"size": path.stat().st_size, "sha256": digest}
    text = json.dumps(details | {"files": listed}, indent=2).encode()
    (folder / MANIFEST).write_bytes(text)
    (folder / SIGNATURE).write_bytes(key.sign(text))
    # Catches a private key that doesn't belong to the public one in this version.
    read_manifest(folder, details["product"])


if __name__ == "__main__":
    sign(
        Path(sys.argv[1]), Path(sys.argv[2]), json.loads(Path(sys.argv[3]).read_text())
    )
