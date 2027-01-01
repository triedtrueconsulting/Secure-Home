"""Lets the TrueNAS run the cameras itself, so that the laptop can be off.

It is the laptop's own program, from usb-os/ and tapo-bridge/. That is too large for the
app's text, so this downloads it once and checks that it is exactly the one this text was
made with. It does nothing until somebody turns it on from the page.
"""

import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Any

SHARED = Path("/shared")
WANTED = SHARED / "run-cameras.json"
CODE = Path("/code")
MAX_BYTES = 20_000_000
LOOK_SECONDS = 2
AGAIN_SECONDS = 60
DONE = "done"


def wanted() -> bool:
    try:
        return json.loads(WANTED.read_text())["on"] is True
    except (OSError, ValueError, KeyError, TypeError):
        return False


def tell(state: str, problem: str | None = None, **more: Any) -> None:
    """For the page. The rest of the program writes the same file once it runs."""
    temporary = SHARED / "station.tmp"
    temporary.touch(0o600)
    temporary.write_text(json.dumps({"state": state, "problem": problem} | more))
    temporary.replace(SHARED / "station.json")


def download(address: str, sha256: str) -> bytes:
    with urllib.request.urlopen(address, timeout=60) as answer:
        data = answer.read(MAX_BYTES + 1)
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("The download is not the one that belongs to this app")
    return data


def install(address: str, sha256: str) -> Path:
    """The folder with the program. Everything in it was checked by its hash."""
    folder = CODE / sha256[:16]
    if (folder / DONE).exists():
        return folder
    tell("downloading")
    print("Downloading the program", flush=True)
    data = download(address, sha256)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as package:
        package.extractall(folder, filter="data")
    # The memory for /tmp is too small to unpack them.
    room = folder / "tmp"
    room.mkdir()
    # Python's own packages, each with the hash that it must have
    subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--no-cache-dir"]
        + ["--disable-pip-version-check", "--root-user-action=ignore"]
        + ["--only-binary=:all:", "--require-hashes", "--target", str(folder / "lib")]
        + ["-r", str(folder / "requirements.txt")],
        check=True,
        env=os.environ | {"TMPDIR": str(room)},
    )
    shutil.rmtree(room)
    (folder / DONE).touch()
    return folder


def newest_here() -> Path | None:
    """An older version, for when the new one can't be downloaded."""
    done = [
        path
        for path in CODE.glob(f"*/{DONE}")
        # One from before the page decided who uses the cameras would never let go.
        if "LEASE" in (path.parent / "supervise.py").read_text()
    ]
    done.sort(key=lambda path: path.stat().st_mtime)
    return done[-1].parent if done else None


def clean_up(used: Path, *kept: str) -> None:
    for folder in CODE.iterdir():
        if folder.is_dir() and folder != used and folder.name not in kept:
            shutil.rmtree(folder, ignore_errors=True)


def run(folder: Path) -> None:
    program = subprocess.Popen([sys.executable, "-u", str(folder / "supervise.py")])
    try:
        while wanted() and program.poll() is None:
            time.sleep(LOOK_SECONDS)
    finally:
        program.terminate()
        program.wait()


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    address, sha256 = os.environ["PACKAGE"], os.environ["PACKAGE_SHA256"]
    said = None
    while True:
        if not wanted():
            if said != "off":
                said = "off"
                tell("off")
                print(
                    "This TrueNAS does not run the cameras until its page says so",
                    flush=True,
                )
            time.sleep(LOOK_SECONDS)
            continue
        said = "on"
        try:
            folder = install(address, sha256)
        except (
            OSError,
            ValueError,
            tarfile.TarError,
            subprocess.SubprocessError,
        ) as error:
            print(f"The camera program was not installed: {error}", flush=True)
            folder = newest_here()
            if folder is None:
                tell(
                    "failed", "The download did not work. It is tried again in a minute"
                )
                time.sleep(AGAIN_SECONDS)
                continue
        else:
            clean_up(folder)
        run(folder)
        time.sleep(LOOK_SECONDS)
