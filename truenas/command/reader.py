"""Brings the program that reads plates and faces, and starts it.

A container of its own, with nothing but the recordings to read. Whatever goes wrong here,
such as a download that fails or too little memory, the cameras and alerts go on.
"""

import os
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import station

CLIPS = Path("/srv/secure-home/clips")
AGAIN_SECONDS = 300


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())
    station.tell = lambda *_, **__: None  # It writes about the camera program.
    while not CLIPS.exists():  # made when this TrueNAS gets cameras
        time.sleep(station.LOOK_SECONDS * 5)
    while True:
        try:
            folder = station.install(
                os.environ["PACKAGE"], os.environ["PACKAGE_SHA256"]
            )
        except (
            OSError,
            ValueError,
            tarfile.TarError,
            subprocess.SubprocessError,
        ) as error:
            print(f"The reader was not installed: {error}", flush=True)
            time.sleep(AGAIN_SECONDS)
            continue
        station.clean_up(folder, "models")
        subprocess.run([sys.executable, "-u", str(folder / "read.py")], check=False)
        time.sleep(AGAIN_SECONDS / 10)
