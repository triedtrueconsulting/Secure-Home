"""Says so at once when this computer loses power, while its battery still lasts.

A thief who pulls the plug, a tripped fuse and a power cut all look the same from
here. The alert comes at any hour, and the cameras keep recording until the battery
is empty.
"""

import logging
import time
from pathlib import Path
from typing import Any

from . import alerts, files, silent

logger = logging.getLogger(__name__)

SUPPLIES = Path("/sys/class/power_supply")
LOOK_SECONDS = 5
# A plug that is pushed back in at once is not worth an alert.
UNPLUGGED_SECONDS = 10
# A loose plug or a flickering supply must not send one alert after another.
STEADY_SECONDS = 120
LOW_PERCENT = 20


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def battery() -> dict[str, Any] | None:
    """How full this computer's battery is and whether it is plugged in, if it has one."""
    found, plugs = None, []
    for supply in sorted(SUPPLIES.glob("*")):
        kind = _read(supply / "type")
        if kind == "Mains":
            plugs.append(_read(supply / "online"))
        # A wireless mouse or keyboard also shows up as a battery.
        elif kind == "Battery" and _read(supply / "scope") != "Device" and not found:
            percent = _read(supply / "capacity")
            if percent.isdigit():
                draining = _read(supply / "status") == "Discharging"
                found = {"percent": int(percent), "charging": not draining}
    # A full battery can say something else than "Discharging" for a while.
    if found and "0" in plugs and "1" not in plugs:
        found["charging"] = False
    return found


class PowerWatch:
    """Remembers what was said, also when the control center restarts."""

    def __init__(self) -> None:
        self._state = files.read_json(files.POWER, {})
        self._changed_at: float | None = None

    def run(self) -> None:
        while True:
            self.look(battery(), time.time())
            time.sleep(LOOK_SECONDS)

    def look(self, now_battery: dict[str, Any] | None, now: float) -> None:
        if now_battery is None:
            return
        since = self._state.get("since")
        if now_battery["charging"] == (since is None):
            self._changed_at = None
        elif self._changed_at is None or self._changed_at > now:  # the clock went back
            self._changed_at = now
        percent = now_battery["percent"]
        if since is None:
            if self._lasted(now, UNPLUGGED_SECONDS):
                self._save({"since": self._changed_at})
                self._changed_at = None
        elif self._lasted(now, STEADY_SECONDS):
            told = self._state.get("told")
            self._save({})
            self._changed_at = None
            if told and not silent.get():
                alerts.send(
                    "The laptop has power again",
                    f"{_clock(now)}. Battery at {percent}%.",
                )
            return
        # Whatever silent mode held back is said when it ends.
        if self._state and not now_battery["charging"] and not silent.get():
            self._tell(percent, now)

    def _lasted(self, now: float, seconds: float) -> bool:
        return self._changed_at is not None and now - self._changed_at >= seconds

    def _tell(self, percent: int, now: float) -> None:
        low = percent <= LOW_PERCENT
        if self._state.get("low") or (self._state.get("told") and not low):
            return
        self._save(self._state | {"told": True, "low": low, "seen": False})
        if low:
            title = "Laptop battery is low"
            text = (
                f"{_clock(now)}. {percent}% left and no power. When it is empty, "
                "alerts and recording stop."
            )
        else:
            title = "The laptop lost power"
            text = (
                f"{_clock(now)}. It was unplugged, or the power is out. It runs on its "
                f"battery now, at {percent}%.\nCheck the cameras before you go there."
            )
        logger.info("%s", title)
        alerts.wake()
        alerts.send(title, text, urgent=True)

    def _save(self, state: dict[str, Any]) -> None:
        self._state = state
        try:
            files.write_json(files.POWER, state)
        except OSError as error:
            # Only needed after a restart, so the alert must not depend on it.
            logger.warning("Could not save the state of the power: %s", error)

    def alert(self) -> dict[str, Any] | None:
        """For the screen, until the power is back or someone marks it as seen."""
        state = self._state
        if not state.get("told") or state.get("seen"):
            return None
        return {
            "title": "Laptop battery is low"
            if state["low"]
            else "This laptop lost power",
            "start": state["since"],
            "detail": "It was unplugged, or the power is out. Alerts and recording "
            "stop when the battery is empty.",
            "night": False,
        }

    def dismiss(self, _body: dict[str, Any]) -> None:
        if self._state:
            self._save(self._state | {"seen": True})


def _clock(now: float) -> str:
    return time.strftime("%H:%M", time.localtime(now))
