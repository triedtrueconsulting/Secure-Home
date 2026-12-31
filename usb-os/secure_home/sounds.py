"""Sounds to play on this computer or on a camera, by pressing a button."""

import html
import logging
import re
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from . import cameras, files, silent
from .live import BRIDGE
from .windows_speaker import WindowsSpeaker

logger = logging.getLogger(__name__)

FOLDER = Path(__file__).parent / "sounds"
GROUPS = {
    "Alert": {
        "siren": "Siren",
        "air-horn": "Air horn",
        "alarm-bell": "Alarm bell",
        "whistle": "Whistle",
        "on-camera": '"You are on camera"',
        "help": '"Can I help you?"',
    },
    "Funny": {
        "sad-trombone": "Sad trombone",
        "drum-joke": "Ba dum tss",
        "clown-horn": "Clown horn",
        "boing": "Boing",
        "whoopee-cushion": "Whoopee cushion",
        "slide-whistle": "Slide whistle",
    },
}
NAMES = {name for group in GROUPS.values() for name in group}
# Not a camera's name, because those have no capital letters
HERE = "Here"
# A sleeping camera wakes up first, and the longest sound takes 10 seconds.
CAMERA_SECONDS = 75


class SoundError(ValueError):
    """The sound was not played, with a reason to show."""


class ThisSpeaker:
    """This computer's own speaker. A newer sound replaces the one that is playing."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._playing: subprocess.Popen | None = None

    def play(self, path: Path) -> None:
        """Play a sound to its end, or until something else stops it."""
        with self._lock:
            self._end()
            playing = self._playing = self._start(path)
        _, problem = playing.communicate()
        if playing.returncode > 0:
            logger.warning("No sound: %s", problem.strip())
            raise SoundError("This computer's speaker did not play it")

    def stop(self) -> None:
        with self._lock:
            self._end()

    def _end(self) -> None:
        if self._playing:
            self._playing.kill()
            self._playing.wait()
            self._playing = None

    @staticmethod
    def _start(path: Path) -> subprocess.Popen:
        # As the user who shows the screen, so that both can use the speaker at once
        # and nothing here plays with administrator rights.
        return subprocess.Popen(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(path)]
            + ["-ac", "2", "-ar", "48000", "-f", "alsa", "default"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            user="kiosk",
            group="audio",
            extra_groups=[],
        )


class NoSpeaker:
    """For the TrueNAS, where only the cameras can play a sound."""

    def play(self, _path: Path) -> None:
        raise SoundError("The TrueNAS has no speaker. Choose a camera")

    def stop(self) -> None:
        pass


speaker = (
    WindowsSpeaker()
    if files.on_windows()
    else NoSpeaker()
    if files.on_nas()
    else ThisSpeaker()
)


def view() -> dict[str, Any]:
    """The buttons, and where a sound can play."""
    places = [] if files.on_nas() else [{"id": HERE, "name": "This computer"}]
    places += [
        {"id": name, "name": name.replace("_", " ").capitalize()}
        for name in cameras.list_cameras()
    ]
    return {
        "groups": [
            {
                "name": group,
                "sounds": [{"id": key, "name": name} for key, name in found.items()],
            }
            for group, found in GROUPS.items()
        ],
        "places": places,
    }


def play(body: dict[str, Any]) -> None:
    """Returns when the sound has ended."""
    name, place = body.get("sound"), body.get("place")
    if not isinstance(name, str) or name not in NAMES:
        raise SoundError("There is no sound like that")
    if silent.get():
        raise SoundError("Silent mode is on. Turn alerts back on to play sounds")
    path = FOLDER / f"{name}.ogg"
    if place == HERE:
        speaker.play(path)
    elif isinstance(place, str) and place in cameras.list_cameras():
        _ask_bridge("POST", place, path.read_bytes())
    else:
        raise SoundError("There is no camera with that name")


def stop(_body: dict[str, Any]) -> None:
    speaker.stop()
    for name in cameras.list_cameras():
        try:
            _ask_bridge("DELETE", name)
        except SoundError as error:
            logger.info("Could not stop the sound on %s: %s", name, error)


def _ask_bridge(method: str, camera: str, sound: bytes | None = None) -> None:
    request = urllib.request.Request(
        f"{BRIDGE}/speak/{camera}",
        sound,
        {"Content-Type": "audio/ogg"} if sound else {},
        method=method,
    )
    try:
        urllib.request.urlopen(request, timeout=CAMERA_SECONDS).close()
    except urllib.error.HTTPError as error:
        page = error.read().decode(errors="replace")
        # The bridge puts its reason after the dash on the error page.
        reason = re.search(r"Error code explanation: \d+ - (.+?)</p>", page, re.S)
        if error.code in (502, 503) and reason:
            raise SoundError(html.unescape(reason[1]).strip().rstrip(".")) from None
        raise SoundError("This camera can't play sounds") from None
    except OSError as error:
        logger.warning("No sound on %s: %s", camera, error)
        raise SoundError("The camera did not answer") from None
