"""Load and check the bridge settings."""

import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

from .settings import check_settings


# full: always the best picture. low: always the camera's smaller one, which saves its
# battery. auto: the smaller one only while the battery is low.
QUALITIES = ("full", "auto", "low")


class ConfigError(ValueError):
    """The settings file has a mistake the user needs to fix."""


@dataclass(frozen=True)
class Config:
    cameras: dict[str, str]
    poll_minutes: int = 10
    max_poll_minutes: int = 30
    watch_seconds: int = 3
    record_seconds: int = 30
    frigate_url: str | None = None
    min_battery: int = 20
    retain_days: int = 14
    max_gb: int = 4
    clips_at_once: int = 1
    # Don't wait for Frigate before a clip can be watched here
    show_at_once: bool = False
    width: int = 2560
    height: int = 1440
    fps: int = 10
    # Wanted camera settings, by camera name.
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Picture quality of live video, by camera name
    quality: dict[str, str] = field(default_factory=dict)

    @property
    def max_bytes_per_camera(self) -> int:
        return self.max_gb * 10**9 // len(self.cameras)


LIMITS = {
    # Polling a C425 every minute has been reported to cut a 25 day charge to 2 days.
    "poll_minutes": (5, 60),
    "max_poll_minutes": (5, 240),
    "watch_seconds": (0, 60),
    "record_seconds": (0, 120),
    "min_battery": (0, 100),
    "retain_days": (1, 365),
    "max_gb": (1, 1000),
    "clips_at_once": (1, 16),
    "width": (320, 3840),
    "height": (180, 2160),
    "fps": (1, 30),
}


def load_config(path: Path) -> Config:
    raw = yaml.safe_load(path.read_text())
    if not isinstance(raw, dict):
        raise ConfigError("The settings file is empty or is not a list of settings")

    unknown = raw.keys() - (
        {item.name for item in fields(Config)} - {"settings", "quality"}
    )
    if unknown:
        raise ConfigError(f"Unknown settings: {', '.join(sorted(map(str, unknown)))}")

    cameras = raw.pop("cameras", None)
    if not isinstance(cameras, dict) or not cameras:
        raise ConfigError("Add at least one camera under 'cameras'")

    hosts, settings, quality = {}, {}, {}
    for name, camera in cameras.items():
        if not re.fullmatch(r"[A-Za-z0-9_]+", str(name)):
            raise ConfigError(
                f"Camera name '{name}' can only use letters, numbers and _"
            )
        if (
            not isinstance(camera, dict)
            or not {"host"} <= camera.keys() <= {"host", "settings", "quality"}
            or not isinstance(camera["host"], str)
        ):
            raise ConfigError(
                f"Camera '{name}' needs a 'host', and can have 'settings' and 'quality'"
            )
        hosts[str(name)] = camera["host"]
        quality[str(name)] = camera.get("quality", "full")
        if quality[str(name)] not in QUALITIES:
            raise ConfigError(f"Camera '{name}': 'quality' must be full, auto or low")
        try:
            settings[str(name)] = check_settings(camera.get("settings", {}))
        except ValueError as error:
            raise ConfigError(f"Camera '{name}': {error}") from error

    frigate_url = raw.pop("frigate_url", None)
    if frigate_url is not None and not re.fullmatch(
        r"https?://\S+[^/\s]", str(frigate_url)
    ):
        raise ConfigError("'frigate_url' must look like http://frigate:5000")

    show_at_once = raw.pop("show_at_once", False)
    if not isinstance(show_at_once, bool):
        raise ConfigError("'show_at_once' must be true or false")

    for name, value in raw.items():
        low, high = LIMITS[name]
        if type(value) is not int or not low <= value <= high:
            raise ConfigError(f"'{name}' must be a whole number from {low} to {high}")

    config = Config(
        cameras=hosts,
        settings=settings,
        quality=quality,
        frigate_url=frigate_url,
        show_at_once=show_at_once,
        **raw,
    )
    if config.max_poll_minutes < config.poll_minutes:
        raise ConfigError("'max_poll_minutes' cannot be below 'poll_minutes'")
    if config.width % 2 or config.height % 2:
        raise ConfigError("'width' and 'height' must be even numbers")
    return config
