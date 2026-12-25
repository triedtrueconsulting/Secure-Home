"""Plays the sound buttons through the PC's speaker.

This system has no speaker of its own inside Windows. The Windows app asks here what to
play, holds each request until there is something, and says when the sound has ended.
"""

import threading
import time
from pathlib import Path
from typing import Any

WAIT_SECONDS = 25
# The app asks again within moments. Without an answer it isn't running.
START_SECONDS = 5
# The longest sound takes 10 seconds.
SOUND_SECONDS = 20


class WindowsSpeaker:
    """Like ThisSpeaker in sounds.py. A newer sound replaces the one that is playing."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._id = 0
        self._sound: str | None = None
        self._heard = self._ended = False
        self._problem: str | None = None

    def _order(self, sound: str | None) -> int:
        """Call with the lock held."""
        # Numbers go on rising after a restart, so the app notices a new order.
        self._id = max(int(time.time() * 1000), self._id + 1)
        self._sound = sound
        self._heard = self._ended = False
        self._problem = None
        self._changed.notify_all()
        return self._id

    def play(self, path: Path) -> None:
        """Play a sound to its end, or until something else stops it."""
        with self._changed:
            mine = self._order(path.stem)
            self._changed.wait_for(
                lambda: self._id != mine or self._heard, START_SECONDS
            )
            if self._id == mine and self._heard:
                self._changed.wait_for(
                    lambda: self._id != mine or self._ended, SOUND_SECONDS
                )
            if self._id != mine:
                return
            worked = self._ended and not self._problem
            self._sound = None  # must not start later
        if not worked:
            raise ValueError("The PC's speaker did not play it")

    def stop(self) -> None:
        with self._changed:
            if self._sound:
                self._order(None)

    # Used by the Windows app

    def next(self, after: int) -> dict[str, Any]:
        """What to play now, or None to be quiet. Waits for a change."""
        with self._changed:
            self._changed.wait_for(lambda: self._id != after, WAIT_SECONDS)
            if self._id != after and self._sound:
                self._heard = True
                self._changed.notify_all()
            return {"id": self._id, "sound": self._sound}

    def done(self, body: dict[str, Any]) -> None:
        with self._changed:
            if body.get("id") == self._id:
                self._ended = True
                self._problem = body.get("problem")
                self._changed.notify_all()
