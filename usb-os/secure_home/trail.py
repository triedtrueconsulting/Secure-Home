"""How one device's signal changed while it was in range, and how busy each hour was.

A trail lives in memory only and is forgotten with the device, a few minutes after its
last signal. The hours hold numbers of devices, and nothing about any one of them.
"""

import math
import statistics
import time
from typing import Any

SLOT_SECONDS = 15
MAX_SLOTS = 40  # ten minutes of steady signals
# The level now, against the level a moment ago
RECENT_SECONDS = 45
EARLIER_SECONDS = 180
MIN_SLOTS = 2
# People turning around, or a car in between, change a signal by less than this.
TREND_DB = 6
HOUR = 3600
SHOWN_HOURS = 24
KEEP_HOURS = 28 * 24
# This many earlier days say what is usual at an hour.
MIN_DAYS = 5
USUAL_SHARE = 0.9


class Trail:
    """The strongest signal in each slot of 15 seconds."""

    def __init__(self) -> None:
        self._slots: list[tuple[int, int]] = []

    def add(self, now: float, signal: int) -> None:
        slot = int(now // SLOT_SECONDS)
        if self._slots and self._slots[-1][0] == slot:
            signal = max(signal, self._slots.pop()[1])
        self._slots.append((slot, signal))
        del self._slots[:-MAX_SLOTS]

    def _between(self, now: float, newest: float, oldest: float) -> list[int]:
        ages = ((now - slot * SLOT_SECONDS, signal) for slot, signal in self._slots)
        return [signal for age, signal in ages if newest <= age < oldest]

    def level(self, now: float) -> int:
        """The usual strength just now, because single signals jump around."""
        recent = self._between(now, 0, RECENT_SECONDS) or [self._slots[-1][1]]
        return round(statistics.median(recent))

    def trend(self, now: float) -> str | None:
        """closer, away or steady, or None if too little was heard to tell."""
        recent = self._between(now, 0, RECENT_SECONDS)
        earlier = self._between(now, RECENT_SECONDS, EARLIER_SECONDS)
        if min(len(recent), len(earlier)) < MIN_SLOTS:
            return None
        change = statistics.median(recent) - statistics.median(earlier)
        if abs(change) < TREND_DB:
            return "steady"
        return "closer" if change > 0 else "away"

    def shown(self, now: float) -> list[list[int]]:
        """Pairs of seconds ago and strength, oldest first."""
        return [
            [max(0, round(now - slot * SLOT_SECONDS)), signal]
            for slot, signal in self._slots
        ]


class Hours:
    """The most devices that were in range at once, for each hour of the last four weeks."""

    def __init__(self, saved: Any = None) -> None:
        self._hours: list[list[int]] = saved if isinstance(saved, list) else []
        self._now = 0

    def add(self, now: float, devices: int, unknown: int) -> None:
        self._now = unknown
        start = int(now // HOUR) * HOUR
        # Hours after this one are left from before the clock was set back.
        self._hours = [
            hour for hour in self._hours if start - KEEP_HOURS * HOUR < hour[0] <= start
        ]
        if not self._hours or self._hours[-1][0] != start:
            self._hours.append([start, 0, 0])
        hour = self._hours[-1]
        hour[1:] = [max(hour[1], devices), max(hour[2], unknown)]

    def kept(self) -> list[list[int]]:
        return self._hours

    def shown(self) -> list[list[int]]:
        return self._hours[-SHOWN_HOURS:]

    def normal(self, now: float) -> dict[str, int | None]:
        """How many unknown devices there are now, and at most on most days at this hour."""
        start = int(now // HOUR) * HOUR
        clock = time.localtime(now).tm_hour
        before = sorted(
            unknown
            for hour, _, unknown in self._hours
            if hour < start and time.localtime(hour).tm_hour == clock
        )
        usual = None
        if len(before) >= MIN_DAYS:
            usual = before[math.ceil(len(before) * USUAL_SHARE) - 1]
        return {"now": self._now, "usual": usual, "days": len(before)}

    def unusual(self, now: float) -> bool:
        normal = self.normal(now)
        return normal["usual"] is not None and normal["now"] > normal["usual"]
