"""Tell whoever is waiting, at once, that a camera noticed motion."""

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

logger = logging.getLogger(__name__)

MAX_WAIT_SECONDS = 50
# Numbers further ahead than this are from before the clock was set back.
AHEAD_MILLISECONDS = 60_000


@dataclass(frozen=True)
class Notice:
    id: int  # milliseconds since 1970, so numbers go on rising after a restart
    camera: str
    recording: bool
    reason: str | None  # why nothing is being recorded


class MotionBoard:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._notices: list[Notice] = []

    def post(self, camera: str, reason: str | None) -> None:
        with self._changed:
            now = int(time.time() * 1000)
            newest = self._notices[-1].id if self._notices else 0
            if newest > now + AHEAD_MILLISECONDS:
                self._notices.clear()
                newest = 0
            number = max(now, newest + 1)
            self._notices.append(Notice(number, camera, reason is None, reason))
            del self._notices[:-20]
            self._changed.notify_all()

    def after(self, number: int, wait: float) -> list[dict]:
        """Notices newer than this one, waiting for the next if there are none."""

        def newer() -> list[dict]:
            ahead = time.time() * 1000 + AHEAD_MILLISECONDS
            return [asdict(one) for one in self._notices if number < one.id <= ahead]

        with self._changed:
            return self._changed.wait_for(newer, min(wait, MAX_WAIT_SECONDS)) or []


def motion_handler(
    camera: str,
    record: Callable[[], str | None],
    board: MotionBoard,
    alert: Callable[[], None] | None = None,
) -> Callable[[], None]:
    """What to do when a camera wakes up. Must not hold up the watcher."""

    def on_motion() -> None:
        try:
            reason = record()
        except OSError:
            # Whoever is waiting must still hear about the movement.
            logger.exception("%s: could not start recording", camera)
            reason = "This computer's storage has a problem"
        board.post(camera, reason)
        if alert:
            threading.Thread(target=alert, daemon=True).start()

    return on_motion
