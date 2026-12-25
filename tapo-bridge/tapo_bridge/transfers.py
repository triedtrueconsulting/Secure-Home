"""How well video gets from one camera to this computer, over the past day."""

import statistics
import threading
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .camera import CameraBusyError

DAY_SECONDS = 24 * 3600
# Enough for a very busy day. More would only use memory.
MAX_KEPT = 1000
# In a smaller clip, starting takes longer than sending.
SPEED_BYTES = 1_000_000


class Transfer:
    """One live video, or one clip copied from the camera's card."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.bytes = 0
        self.seconds = 0.0
        # From asking for it to the first piece, which includes waking the camera
        self.wait: float | None = None
        # The longest time without any video in the middle of it
        self.longest_pause = 0.0
        # None, "failed" if nothing came, or "broke off"
        self.problem: str | None = None
        self._started = time.monotonic()
        self._last = 0.0

    def add(self, size: int) -> None:
        now = time.monotonic()
        if self.wait is None:
            self.wait = now - self._started
        else:
            self.longest_pause = max(self.longest_pause, now - self._last)
        self._last = now
        self.bytes += size

    def end(self, failed: bool) -> None:
        self.seconds = time.monotonic() - self._started
        if not self.bytes:
            self.problem = "failed"
        elif failed:
            self.problem = "broke off"


class Transfers:
    def __init__(self) -> None:
        self._since = time.time()
        self._kept: deque[tuple[float, Transfer]] = deque(maxlen=MAX_KEPT)
        self._lock = threading.Lock()

    @contextmanager
    def measure(self, kind: str) -> Iterator[Transfer]:
        """Measure what happens inside. The caller adds every piece it receives."""
        one = Transfer(kind)
        try:
            yield one
        except CameraBusyError:
            raise  # someone else is watching, which says nothing about the connection
        except Exception:
            one.end(failed=True)
            self._keep(one)
            raise
        one.end(failed=False)
        self._keep(one)

    def _keep(self, one: Transfer) -> None:
        with self._lock:
            self._kept.append((time.time(), one))

    def summary(self) -> dict[str, Any]:
        """The past day in numbers. None means that there was nothing to measure."""
        now = time.time()
        with self._lock:
            kept = [(at, one) for at, one in self._kept if now - at < DAY_SECONDS]
        live = [one for _, one in kept if one.kind == "live" and one.bytes]
        clips = [one for _, one in kept if one.kind == "clip" and not one.problem]
        speeds = [
            one.bytes * 8 / one.seconds / 1e6
            for one in clips
            if one.bytes >= SPEED_BYTES and one.seconds > 0
        ]
        at, last = kept[-1] if kept else (None, None)
        return {
            # Less than a day ago after a restart
            "since": max(self._since, now - DAY_SECONDS),
            "good": sum(not one.problem for _, one in kept),
            "failed": sum(one.problem == "failed" for _, one in kept),
            "broke_off": sum(one.problem == "broke off" for _, one in kept),
            "bytes": sum(one.bytes for _, one in kept),
            "wait_seconds": _middle([one.wait for one in live]),
            "longest_pause": round(max((o.longest_pause for o in live), default=0), 1)
            if live
            else None,
            # How fast the Wi-Fi is. Live video only comes as fast as it is filmed.
            "clip_mbps": _middle(speeds),
            "last_at": at,
            "last_problem": last.problem if last else None,
        }


def _middle(values: list[float]) -> float | None:
    return round(statistics.median(values), 1) if values else None
