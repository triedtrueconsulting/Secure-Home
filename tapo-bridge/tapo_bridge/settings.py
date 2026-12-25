"""Read a camera's health and keep its settings the way config.yml says.

Everything here runs while the camera is already awake for a clip check, and
writes only what differs, so it adds no wake-ups.
"""

import logging
import time
from typing import Any, Protocol

logger = logging.getLogger(__name__)

LEVELS = {"low": "20", "normal": "50", "high": "80"}
# Newer and older firmwares name the same three modes differently.
NIGHT_VISION = {
    "infrared": ("inf_night_vision", "on"),
    "color": ("wtl_night_vision", "off"),
    "smart": ("md_night_vision", "auto"),
}
SWITCHES = (
    "motion_detection",
    "person_detection",
    "vehicle_detection",
    "privacy_mode",
)
# The camera rejects clip settings outside these limits.
CLIP_SECONDS = (20, 120)

# What a camera is thought to answer without a microSD card
NO_CARD = ("missing", "offline")

MAX_ATTEMPTS = 3
MAX_CLOCK_ERROR_SECONDS = 120

READS = {
    "getConnectionType": {"network": {"get_connection_type": []}},
    "getSdCardStatus": {"harddisk_manage": {"table": ["hd_info"]}},
    "getLensMaskConfig": {"lens_mask": {"name": ["lens_mask_info"]}},
    "getDetectionConfig": {"motion_detection": {"name": ["motion_det"]}},
    "getPersonDetectionConfig": {"people_detection": {"name": ["detection"]}},
    "getVehicleDetectionConfig": {"vehicle_detection": {"name": ["detection"]}},
    "getNightVisionModeConfig": {"image": {"name": ["switch"]}},
    "getLdc": {"image": {"name": ["common"]}},
    "getClipsConfig": {"clips": {"name": "config"}},
    "getClockStatus": {"system": {"name": "clock_status"}},
    "getBatteryStatus": {"battery": {"name": "status"}},
}


class AwakeCamera(Protocol):
    def request(self, requests: dict[str, dict]) -> dict[str, dict]: ...


def check_settings(raw: Any) -> dict[str, Any]:
    """Return the settings if they are valid, or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("'settings' must be a list of settings")
    for name, value in raw.items():
        if name in SWITCHES:
            valid, expected = type(value) is bool, "on or off"
        elif name == "motion_sensitivity":
            valid, expected = value in LEVELS, "low, normal or high"
        elif name == "night_vision":
            valid, expected = value in NIGHT_VISION, "infrared, color or smart"
        elif name == "clip_seconds":
            low, high = CLIP_SECONDS
            valid = type(value) is int and low <= value <= high
            expected = f"a whole number from {low} to {high}"
        else:
            raise ValueError(f"unknown setting '{name}'")
        if not valid:
            raise ValueError(f"'{name}' must be {expected}")
    return raw


def dig(data: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_on(value: Any) -> bool | None:
    return {"on": True, "off": False}.get(value) if isinstance(value, str) else None


def yes_or_no(value: Any) -> bool | None:
    """Firmwares write this as true, "YES" or "NO"."""
    if isinstance(value, str):
        return {"yes": True, "no": False}.get(value.lower())
    return value if isinstance(value, bool) else None


def level_name(percent: Any) -> str | None:
    number = to_int(percent)
    if number is None:
        return None
    return "low" if number <= 33 else "normal" if number <= 66 else "high"


def read_state(replies: dict[str, dict]) -> dict[str, Any]:
    """Turn the camera's answers into plain values. None means it did not say."""
    motion = dig(replies, "getDetectionConfig", "motion_detection", "motion_det")
    new_mode = dig(
        replies, "getNightVisionModeConfig", "image", "switch", "night_vision_mode"
    )
    old_mode = dig(replies, "getLdc", "image", "common", "inf_type")
    camera_time = to_int(
        dig(replies, "getClockStatus", "system", "clock_status", "seconds_from_1970")
    )
    battery = dig(replies, "getBatteryStatus", "battery", "status")
    return {
        "motion_detection": is_on(dig(motion, "enabled")),
        "motion_sensitivity": level_name(dig(motion, "digital_sensitivity")),
        "person_detection": is_on(
            dig(
                replies,
                "getPersonDetectionConfig",
                "people_detection",
                "detection",
                "enabled",
            )
        ),
        "vehicle_detection": is_on(
            dig(
                replies,
                "getVehicleDetectionConfig",
                "vehicle_detection",
                "detection",
                "enabled",
            )
        ),
        "night_vision": next(
            (
                name
                for name, (new, old) in NIGHT_VISION.items()
                if new_mode == new or (new_mode is None and old_mode == old)
            ),
            None,
        ),
        "privacy_mode": is_on(
            dig(replies, "getLensMaskConfig", "lens_mask", "lens_mask_info", "enabled")
        ),
        "clip_seconds": to_int(
            dig(replies, "getClipsConfig", "clips", "config", "clips_length")
        ),
        "sd_card": sd_card_state(replies.get("getSdCardStatus")),
        "wifi_signal_dbm": to_int(dig(replies, "getConnectionType", "rssiValue")),
        "clock_error_seconds": (
            None if camera_time is None else round(camera_time - time.time())
        ),
        # Measured inside the battery, in degrees Celsius
        "battery_temperature": to_int(dig(battery, "battery_temperature")),
        "battery_charging": yes_or_no(dig(battery, "battery_charging")),
        "battery_overheated": yes_or_no(dig(battery, "battery_overheated")),
    }


def sd_card_state(reply: dict | None) -> str | None:
    disks = dig(reply, "harddisk_manage", "hd_info")
    if not isinstance(disks, list):
        return None
    for disk in disks:
        for details in disk.values() if isinstance(disk, dict) else ():
            if status := dig(details, "status"):
                return str(status)
    return "missing"


def find_warnings(state: dict[str, Any]) -> list[str]:
    """List what would make the camera miss or misdate an event."""
    warnings = []
    if state["privacy_mode"]:
        warnings.append("Privacy mode is on, so the camera sees and records nothing")
    if state["motion_detection"] is False:
        warnings.append("Motion detection is off, so the camera records nothing")
    if state["sd_card"] not in (None, "normal", *NO_CARD):
        warnings.append(f"The microSD card is '{state['sd_card']}', clips may be lost")
    clock_error = state["clock_error_seconds"]
    if clock_error is not None and abs(clock_error) > MAX_CLOCK_ERROR_SECONDS:
        warnings.append(f"The camera's clock is off by {abs(clock_error)} seconds")
    return warnings


def build_write(name: str, value: Any, replies: dict[str, dict]) -> dict[str, dict]:
    """Build the request that changes one setting, in the form the camera uses."""
    switch = "on" if value else "off"
    if name == "motion_detection":
        return {
            "setDetectionConfig": {
                "motion_detection": {"motion_det": {"enabled": switch}}
            }
        }
    if name == "motion_sensitivity":
        label = "medium" if value == "normal" else value
        fields = {"digital_sensitivity": LEVELS[value], "sensitivity": label}
        return {"setDetectionConfig": {"motion_detection": {"motion_det": fields}}}
    if name == "person_detection":
        fields = {"detection": {"enabled": switch}}
        return {"setPersonDetectionConfig": {"people_detection": fields}}
    if name == "vehicle_detection":
        fields = {"detection": {"enabled": switch}}
        return {"setVehicleDetectionConfig": {"vehicle_detection": fields}}
    if name == "privacy_mode":
        fields = {"lens_mask_info": {"enabled": switch}}
        return {"setLensMaskConfig": {"lens_mask": fields}}
    if name == "night_vision":
        new, old = NIGHT_VISION[value]
        mode = ("getNightVisionModeConfig", "image", "switch", "night_vision_mode")
        if dig(replies, *mode) is not None:
            fields = {"switch": {"night_vision_mode": new}}
            return {"setNightVisionModeConfig": {"image": fields}}
        return {"setDayNightModeConfig": {"image": {"common": {"inf_type": old}}}}
    if name == "clip_seconds":
        # The camera wants all clip fields together, so send the others back as is.
        current = dig(replies, "getClipsConfig", "clips", "config")
        fields = {
            key: number
            for key in ("record_buffer", "retrigger_time")
            if (number := to_int(current.get(key))) is not None
        }
        fields["clips_length"] = value
        return {"setClipsConfig": {"clips": {"config": fields}}}
    raise ValueError(name)


class Caretaker:
    """Look after one camera. The latest findings are in state and warnings."""

    def __init__(self, name: str, wanted: dict[str, Any]) -> None:
        self.camera_name = name
        self.state: dict[str, Any] = {}
        self.warnings: list[str] = []
        self._checked_at: float | None = None
        self._wanted = wanted
        self._attempts: dict[str, int] = {}

    def minutes_since_check(self) -> int | None:
        if self._checked_at is None:
            return None
        return round((time.monotonic() - self._checked_at) / 60)

    def check(self, camera: AwakeCamera) -> None:
        replies = camera.request(READS)
        state = read_state(replies)
        problems = []
        for name, value in self._wanted.items():
            if state[name] == value:
                self._attempts.pop(name, None)
            elif state[name] is None:
                problems.append(f"The camera does not report '{name}', left unchanged")
            elif self._attempts.get(name, 0) >= MAX_ATTEMPTS:
                problems.append(f"The camera does not accept '{name}'")
            else:
                self._attempts[name] = self._attempts.get(name, 0) + 1
                if camera.request(build_write(name, value, replies)):
                    logger.info("%s: set %s to %s", self.camera_name, name, value)
                    state[name] = value

        warnings = find_warnings(state) + problems
        for warning in warnings:
            if warning not in self.warnings:
                logger.warning("%s: %s", self.camera_name, warning)
        self.state, self.warnings = state, warnings
        self._checked_at = time.monotonic()
