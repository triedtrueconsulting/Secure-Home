"""Where things live, and safe reading and writing of small files."""

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ETC = Path("/etc/secure-home")
STATE = Path("/var/lib/secure-home")
RUN = Path("/run/secure-home")
DATA = Path("/srv/secure-home")

SETTINGS = ETC / "settings.json"
# Only there when this system runs inside the Windows app
WINDOWS = ETC / "windows.json"
# Only there when this system runs in the TrueNAS app: the networks to look for cameras
NAS = ETC / "nas.json"
TAPO_CONFIG = ETC / "tapo.yml"
# The TrueNAS that this laptop gives its cameras to, and that they have been handed over
NAS_CAMERAS = ETC / "nas-cameras.json"
NAS_RUNS = ETC / "nas-runs-cameras"
# On a TrueNAS, what its reader found in the clips. See clip_reads.py.
READS = Path("/reads")
TAPO_PASSWORD = ETC / "tapo.env"
FRIGATE_CONFIG = DATA / "frigate" / "config.yml"
CLIPS = DATA / "clips"
DEVICES = STATE / "devices.json"
# Which camera has which name, so that one with a new address is found again
CAMERA_IDS = STATE / "camera-ids.json"
WIFI_LOG = STATE / "wifi-log.json"
WIFI_NOW = RUN / "wifi.json"
# How many devices were in range in each hour of the last day
WIFI_HOURS = STATE / "wifi-hours.json"
WIFI_SEEN = STATE / "wifi-seen.json"
# Attacks, copied networks, hotspots, quiet cameras and arrivals
WIFI_EVENTS = STATE / "wifi-events.json"
PROTECTION_NOW = RUN / "protection.json"
PROTECTION_SEEN = STATE / "protection-seen.json"
# Writing here turns the screen on and plays the alert sound.
WAKE = RUN / "wake"
IDLE = RUN / "kiosk" / "idle"
# When the dashboard on the screen last asked for news, which it does every few seconds
DASHBOARD = RUN / "dashboard"
# Only there on a TrueNAS that stands by while the Windows PC runs the cameras
PAUSED = RUN / "paused"
# Since when this computer has no power, and what was said about it
POWER = RUN / "power.json"

DEFAULT_SETTINGS = {
    # full: Frigate runs here. lite: Tapo clips only. screen: shows another computer's Frigate.
    "mode": "lite",
    # The computer that runs Frigate, for "screen", or in Lite mode for plates and faces
    "server": "",
    "night": {"from": "20:00", "to": "06:00"},
    # When what the cameras see raises an alert: "night", "always" or "hours", which are
    # the ones given here
    "alert_hours": {"when": "night", "from": "06:00", "to": "22:00"},
    # Show a Tapo camera live by itself when it notices movement in the alert hours
    "motion_live": True,
    # Windows only: make a smaller video of the Tapo cameras for Frigate
    "light_video": False,
    "wifi": {
        "enabled": True,
        # Where the adapter is, so an alert says which area to check
        "place": "House",
        "adapter": "auto",
        # Frigate camera that films the area around the Wi-Fi adapter
        "camera": "",
        # Ignore anything weaker than this, in dBm. Closer to 0 means nearer.
        "min_signal": -75,
        "keep_days": 14,
        # Only for a camera network made by a separate router or access point:
        # its name, and the addresses of your own transmitters.
        "network": "",
        "access_points": [],
    },
}


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except ValueError:  # damaged, for example by a power cut
        logger.warning("Could not read %s, starting over", path.name)
        return default


def write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Replace a file in one step, so a power cut never leaves half of it."""
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(descriptor, "w") as file:
        os.fchmod(file.fileno(), mode)
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data, indent=2) + "\n")


def wake(now: float) -> None:
    """Turn the screen on and play the alert sound. Never stops the alert itself."""
    try:
        WAKE.write_text(str(now))
    except OSError as error:
        logger.warning("Could not wake the screen: %s", error)


def load_settings() -> dict[str, Any]:
    saved = read_json(SETTINGS, {})
    wifi = DEFAULT_SETTINGS["wifi"] | saved.get("wifi", {})
    night = DEFAULT_SETTINGS["night"] | saved.get("night", {})
    hours = DEFAULT_SETTINGS["alert_hours"] | saved.get("alert_hours", {})
    changed = {"wifi": wifi, "night": night, "alert_hours": hours}
    return DEFAULT_SETTINGS | saved | changed


def way_to_run(settings: dict[str, Any]) -> str:
    """The mode, or "helped": Lite, while Frigate on another computer reads the plates
    and faces in the clips."""
    if NAS_RUNS.exists():
        return "lite"  # Nothing else may connect to the cameras then.
    helped = settings["mode"] == "lite" and settings["server"]
    return "helped" if helped else settings["mode"]


def reads_clips() -> bool:
    """Whether a program beside this one reads the plates and faces in saved clips."""
    return on_nas() and (READS / "state.json").exists()


def reads_plates(settings: dict[str, Any]) -> bool:
    return way_to_run(settings) != "lite" or reads_clips()


def save_settings(settings: dict[str, Any]) -> None:
    write_text(SETTINGS, json.dumps(settings, indent=2) + "\n", 0o640)
    # The sensors run without administrator rights and have to read this.
    shutil.chown(SETTINGS, group="secure-home")


# What Frigate calls them. They never count as visitors.
ANIMALS = {"cow", "horse", "sheep", "dog", "cat", "bird", "bear", "deer", "goat"}


def on_windows() -> bool:
    return WINDOWS.exists()


def on_nas() -> bool:
    return NAS.exists()


def is_guest() -> bool:
    """Whether another system looks after the Wi-Fi, the power and the sign-in."""
    return on_windows() or on_nas()


def computer() -> str:
    """What to call this computer in a message."""
    return "PC" if on_windows() else "TrueNAS" if on_nas() else "laptop"


def _is_between(hours: dict[str, str], moment: float) -> bool:
    clock = time.strftime("%H:%M", time.localtime(moment))
    start, end = hours["from"], hours["to"]
    if start <= end:
        return start <= clock < end
    return clock >= start or clock < end


def is_night(settings: dict[str, Any], moment: float) -> bool:
    return _is_between(settings["night"], moment)


def may_alert(settings: dict[str, Any], moment: float) -> bool:
    """Whether what a camera sees at this time should raise an alert."""
    hours = settings["alert_hours"]
    if hours["when"] == "always":
        return True
    if hours["when"] == "hours":
        return _is_between(hours, moment)
    return is_night(settings, moment)
