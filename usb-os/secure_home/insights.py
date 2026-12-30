"""What the Wi-Fi and Bluetooth signals say together, for the top of the Nearby page.

These are conclusions from numbers that the sensors already have: how a signal changes,
how long it has been here, how busy this hour usually is, and what the cameras noticed.
None of them says who somebody is, and none links a device to an earlier visit.
"""

from typing import Any

from .trail import MIN_DAYS

# Things this close in time are worth looking at together.
TOGETHER_SECONDS = 5 * 60
SENSORS_SECONDS = 2 * 60
RECENT_SECONDS = 30 * 60
# A device that never moves in this time is more likely a thing than a visitor.
STAYS_SECONDS = 3 * 3600


def conclusions(
    devices: list[dict[str, Any]],
    normal: dict[str, dict[str, Any] | None],
    clips: list[dict[str, Any]],
    now: float,
) -> list[dict[str, Any]]:
    """The most urgent first. The page turns each one into a sentence."""
    unknown = [device for device in devices if device["status"] == "unknown"]
    found: list[dict[str, Any]] = [
        {"what": "closer", "device": device["id"], "feet": device["estimate"]["likely"]}
        for device in unknown
        if device["trend"] == "closer"
    ]
    arrived = {device["id"]: now - device["seconds"] for device in unknown}
    if camera := _with_camera(arrived, clips, now):
        found.append(camera)
    if _both_sensors(unknown):
        found.append({"what": "both"})
    for kind, hour in normal.items():
        if hour and hour["usual"] is not None and hour["now"] > hour["usual"]:
            found.append({"what": "unusual", "kind": kind} | hour)
    found += [
        {"what": "stays", "device": device["id"], "seconds": device["seconds"]}
        for device in unknown
        if device["kind"] == "bluetooth"
        and device["seconds"] >= STAYS_SECONDS
        and device["trend"] == "steady"
    ]
    days = [hour["days"] for hour in normal.values() if hour]
    if days and min(days) < MIN_DAYS:
        found.append({"what": "learning", "days": min(days), "needed": MIN_DAYS})
    return found


def _with_camera(
    arrived: dict[str, float], clips: list[dict[str, Any]], now: float
) -> dict[str, Any] | None:
    """The newest movement on camera that came with a new unknown device."""
    for clip in sorted(clips, key=lambda clip: -clip["start"]):
        if not 0 <= now - clip["start"] <= RECENT_SECONDS:
            continue
        near = [
            (abs(start - clip["start"]), device)
            for device, start in arrived.items()
            if abs(start - clip["start"]) <= TOGETHER_SECONDS
        ]
        if near:
            return {
                "what": "camera",
                "camera": clip["camera"],
                "time": clip["start"],
                "device": min(near)[1],
            }
    return None


def _both_sensors(unknown: list[dict[str, Any]]) -> bool:
    recent = [device for device in unknown if device["seconds"] <= RECENT_SECONDS]
    return any(
        abs(one["seconds"] - other["seconds"]) <= SENSORS_SECONDS
        for one in recent
        for other in recent
        if one["kind"] == "wifi" and other["kind"] == "bluetooth"
    )
