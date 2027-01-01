"""Add and remove Tapo cameras for the bridge, and for Frigate in full mode."""

import ipaddress
import os
import re
import subprocess
from io import StringIO
from pathlib import Path
from typing import Any

import yaml
from ruamel.yaml import YAML

from . import camera_net, files, windows

# Smaller than the camera's own picture. Making the stream costs processor time all
# day, and Frigate looks for people and vehicles in a much smaller picture anyway.
WIDTH, HEIGHT, FPS = 1280, 720, 5
# With fewer cores, Frigate looks for people in a smaller picture. In a test with two
# cores it then skipped about a fifth of the pictures of a clip instead of two fifths.
ENOUGH_CORES = 4
SMALL_WIDTH, SMALL_HEIGHT = 640, 360
CPU_INFO = Path("/proc/cpuinfo")
# What a small computer keeps up with.
MAX_CAMERAS = 3
# Space for played clips. In Lite mode they are the only recordings.
CLIPS_GB = {"lite": 12}
# The TrueNAS app says how much it may use.
NAS_GB = 100
# Picture quality of a Tapo camera: always the best, the camera's smaller picture only
# while its battery is low, or always the smaller one. The bridge knows the same words.
QUALITIES = ("full", "auto", "low")
CAMERA_NAME = re.compile(r"[a-z][a-z0-9_]{0,30}")

BASE_FRIGATE_CONFIG = """\
# Made by Secure-Home. You can change it here or in Frigate's own settings.
mqtt:
  enabled: false

detectors:
  ov:
    type: openvino
    device: CPU
model:
  width: 300
  height: 300
  input_tensor: nhwc
  input_pixel_format: bgr
  path: /openvino-model/ssdlite_mobilenet_v2.xml
  labelmap_path: /openvino-model/coco_91cl_bkgr.txt

# Light settings for a small computer: 5 pictures a second for detection, the
# camera's own video saved without converting it, and nothing kept without motion.
detect:
  enabled: true
  fps: 5
objects:
  track: [person, car]
record:
  enabled: true
  continuous:
    days: 0
  motion:
    days: 1
  alerts:
    retain:
      days: 30
  detections:
    retain:
      days: 7
snapshots:
  enabled: true
birdseye:
  enabled: false

# Plate and face reading need more processor time. Turn on one at a time.
lpr:
  enabled: false
face_recognition:
  enabled: false

cameras: {}
version: 0.18-0
"""


class CameraError(ValueError):
    """Something the user typed needs fixing."""


def list_cameras() -> dict[str, str]:
    try:
        saved = yaml.safe_load(files.TAPO_CONFIG.read_text()) or {}
    except FileNotFoundError:
        return {}
    return {name: camera["host"] for name, camera in saved["cameras"].items()}


def qualities() -> dict[str, str]:
    try:
        saved = yaml.safe_load(files.TAPO_CONFIG.read_text()) or {}
    except FileNotFoundError:
        return {}
    return {
        name: camera.get("quality", "full") for name, camera in saved["cameras"].items()
    }


def set_quality(name: str, quality: str, mode: str) -> None:
    chosen = qualities()
    if name not in chosen:
        raise CameraError("There is no camera with that name")
    if quality not in QUALITIES:
        raise CameraError("Choose one of the qualities in the list")
    if chosen[name] == quality:
        return
    if files.NAS_RUNS.exists():
        _on_nas("quality", {"name": name, "quality": quality})
        return
    _save(list_cameras(), mode, chosen | {name: quality})
    _restart([collector()])


def can_lighten(mode: str) -> bool:
    """Whether Frigate gets a larger video that could be made smaller."""
    return files.on_windows() and mode == "full"


def set_light_video(enabled: bool) -> None:
    settings = files.load_settings()
    mode = settings["mode"]
    if not can_lighten(mode):
        raise CameraError("This computer already uses the smaller video")
    if settings["light_video"] == enabled:
        return
    before = detect_size()
    files.save_settings(settings | {"light_video": enabled})
    names = list_cameras()
    if not names:
        return
    _save(names, mode)

    def resize(config: dict) -> None:
        width, height = detect_size()
        for name in names:
            detect = ((config.get("cameras") or {}).get(name) or {}).get("detect") or {}
            # A size that somebody chose in Frigate stays as it is.
            if (detect.get("width"), detect.get("height")) == before:
                detect |= {"width": width, "height": height}

    _edit_frigate(resize)
    restart_services(mode)


def check_name(name: str) -> None:
    """Whether another camera can be added under this name."""
    cameras = list_cameras()
    if not CAMERA_NAME.fullmatch(name):
        raise CameraError(
            "Start the name with a letter, and use only small letters, numbers and _"
        )
    if name in cameras:
        raise CameraError("There is already a camera with that name")
    most = windows.MAX_CAMERAS if files.is_guest() else MAX_CAMERAS
    if len(cameras) >= most:
        raise CameraError(f"Secure-Home runs up to {most} cameras. Remove one first")


def saved_password() -> str | None:
    """The password that all cameras share, or None before the first one."""
    try:
        text = files.TAPO_PASSWORD.read_text()
    except FileNotFoundError:
        return None
    saved = re.fullmatch(r'TAPO_PASSWORD="(.*)"\n?', text)
    return re.sub(r'\\([\\"$`])', r"\1", saved[1]) if saved and saved[1] else None


def _save_password(password: str) -> None:
    escaped = re.sub(r'([\\"$`])', r"\\\1", password)
    files.write_text(files.TAPO_PASSWORD, f'TAPO_PASSWORD="{escaped}"\n')


def add_camera(name: str, host: str, password: str, mode: str) -> None:
    check_name(name)
    cameras = list_cameras()
    try:
        ipaddress.IPv4Address(host)
    except ValueError:
        raise CameraError("The address should look like 192.168.1.50") from None
    for other, address in cameras.items():
        if address == host:  # two connections would keep pushing each other out
            raise CameraError(f"That address already belongs to {other}")
    if not password and not files.TAPO_PASSWORD.exists():
        raise CameraError("Enter the password of your Tapo account")
    if "\n" in password:
        raise CameraError("The password cannot contain a line break")

    if files.NAS_RUNS.exists():
        _on_nas("add", {"name": name, "host": host, "password": password})
        return
    if password:
        _save_password(password)
    camera_net.reserve(host)
    _save(cameras | {name: host}, mode)
    if mode == "full":
        _edit_frigate(lambda config: _add_to_frigate(config, name))
    restart_services(mode)


def remove_camera(name: str, mode: str) -> None:
    cameras = list_cameras()
    if cameras.pop(name, None) is None:
        raise CameraError("There is no camera with that name")
    if files.NAS_RUNS.exists():
        _on_nas("remove", {"name": name})
        return
    # Another camera may get the same name later.
    ids = files.read_json(files.CAMERA_IDS, {})
    if ids.pop(name, None):
        files.write_json(files.CAMERA_IDS, ids)
    _save(cameras, mode)
    if mode == "full":
        _edit_frigate(lambda config: _remove_from_frigate(config, name))
    restart_services(mode)


def _on_nas(what: str, body: dict[str, str]) -> None:
    from .handover import handover  # needs this module itself

    handover.change(what, body)


def replace(cameras: dict[str, str], quality: dict[str, str]) -> bool:
    """Take over the list of the TrueNAS. Whether that changed anything."""
    if cameras == list_cameras() and quality == qualities():
        return False
    _save(cameras, "lite", quality)
    return True


def take_over(body: dict[str, Any]) -> None:
    """On a TrueNAS that stands by: run what the Windows PC runs."""
    try:
        wanted = {str(name): one for name, one in body["cameras"].items()}
        hosts = {
            name: str(ipaddress.IPv4Address(one["host"]))
            for name, one in wanted.items()
        }
        quality = {name: one["quality"] for name, one in wanted.items()}
        password = str(body["password"])
        hours = {
            part: {key: str(body[part][key]) for key in files.DEFAULT_SETTINGS[part]}
            for part in ("night", "alert_hours")
        }
    except (KeyError, TypeError, AttributeError, ValueError):
        raise CameraError("The list of cameras is not readable") from None
    times = [
        text for part in hours.values() for key, text in part.items() if key != "when"
    ]
    if (
        len(wanted) > windows.MAX_CAMERAS
        or not all(CAMERA_NAME.fullmatch(name) for name in wanted)
        or not set(quality.values()) <= set(QUALITIES)
        or not all(re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", one) for one in times)
        or hours["alert_hours"]["when"] not in ("night", "always", "hours")
        or "\n" in password
    ):
        raise CameraError("The list of cameras is not usable")
    settings = files.load_settings()
    if settings != settings | hours:
        files.save_settings(settings | hours)
    fresh = bool(password) and password != saved_password()
    if fresh:
        _save_password(password)
    if replace(hosts, quality) or fresh:
        # Some may have another address, or be another camera.
        files.CAMERA_IDS.unlink(missing_ok=True)
        _restart([collector()])


def move(moves: dict[str, tuple[str, str]], mode: str) -> None:
    """Change addresses. For each camera: the one it had, and its new one."""
    cameras = list_cameras()
    # Somebody may have removed or changed a camera during the search.
    moves = {n: move for n, move in moves.items() if cameras.get(n) == move[0]}
    if not moves:
        return
    for name, (old, new) in moves.items():
        for other, address in cameras.items():
            # Two connections to one camera would keep pushing each other out. The
            # other one isn't there any more, and is found when it answers again.
            if address == new and other not in moves:
                cameras[other] = old
        cameras[name] = new
    _save(cameras, mode)
    _restart([collector()])


def ensure_frigate_config() -> None:
    if not files.FRIGATE_CONFIG.exists():
        files.FRIGATE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        text = windows.FRIGATE_CONFIG if files.on_windows() else BASE_FRIGATE_CONFIG
        files.write_text(files.FRIGATE_CONFIG, text)


def bring_up_to_date() -> None:
    """Give cameras and settings from an older version what this one does better.

    Runs inside the Windows app each time it connects, and changes nothing twice.
    """
    names = list_cameras()
    mode = files.load_settings()["mode"]
    if names and mode == "full":
        before = files.TAPO_CONFIG.read_text()
        _save(names, mode)
        if files.TAPO_CONFIG.read_text() != before:
            _restart(["secure-home-bridge"])
    if not files.FRIGATE_CONFIG.exists():
        return
    editor = YAML()
    config = editor.load(files.FRIGATE_CONFIG.read_text())
    if windows.bring_up_to_date(config):
        text = StringIO()
        editor.dump(config, text)
        files.write_text(files.FRIGATE_CONFIG, text.getvalue())
        _restart(["secure-home-frigate"])


def collector() -> str:
    """The service that talks to the Tapo cameras. Only Lite mode needs no video stream."""
    way = files.way_to_run(files.load_settings())
    return "secure-home-clips" if way == "lite" else "secure-home-bridge"


def rewrite() -> None:
    """Save the cameras again, after the way to run has changed."""
    _save(list_cameras(), files.load_settings()["mode"])


def restart_services(mode: str) -> None:
    services = {
        "full": ["secure-home-bridge", "secure-home-frigate"],
        "lite": [collector()],
        "screen": ["secure-home-bridge"],
    }.get(mode, [])
    if services:
        _restart(services)


def _restart(services: list[str]) -> None:
    subprocess.run(["systemctl", "--no-block", "restart", *services], check=True)


def _save(
    cameras: dict[str, str], mode: str, quality: dict[str, str] | None = None
) -> None:
    quality = qualities() if quality is None else quality
    if not cameras:
        files.TAPO_CONFIG.unlink(missing_ok=True)
        return
    config = {
        "cameras": {
            name: {"host": host}
            | (
                {"quality": quality[name]}
                if quality.get(name, "full") != "full"
                else {}
            )
            for name, host in cameras.items()
        },
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
    }
    if mode in CLIPS_GB:
        config["max_gb"] = CLIPS_GB[mode]
    if files.on_nas():
        config["max_gb"] = files.read_json(files.NAS, {}).get("max_gb", NAS_GB)
        config["retain_days"] = files.read_json(files.NAS, {}).get("keep_days", 30)
    if files.way_to_run(files.load_settings()) == "helped":
        config["show_at_once"] = True
    if files.on_windows():
        config |= windows.BRIDGE | {"max_gb": windows.CLIPS_GB}
        if files.load_settings()["light_video"]:
            config |= {"width": WIDTH, "height": HEIGHT, "fps": FPS}
    # The bridge runs without administrator rights and has to read this.
    files.write_text(files.TAPO_CONFIG, yaml.safe_dump(config, sort_keys=False), 0o644)


def _edit_frigate(change) -> None:
    ensure_frigate_config()
    editor = YAML()  # keeps the comments
    config = editor.load(files.FRIGATE_CONFIG.read_text())
    change(config)
    text = StringIO()
    editor.dump(config, text)
    files.write_text(files.FRIGATE_CONFIG, text.getvalue())


def core_count() -> int:
    text = CPU_INFO.read_text()
    sockets = re.findall(r"^physical id\s*: (\d+)$", text, re.MULTILINE)
    cores = re.findall(r"^core id\s*: (\d+)$", text, re.MULTILINE)
    # Two threads of one core have the same pair of numbers.
    return len(set(zip(sockets, cores, strict=False))) or os.cpu_count() or 1


def detect_size() -> tuple[int, int]:
    """The picture Frigate searches. Recordings keep their full size."""
    if core_count() < ENOUGH_CORES:
        return SMALL_WIDTH, SMALL_HEIGHT
    if files.on_windows() and not files.load_settings()["light_video"]:
        # A larger picture, so that plates and faces can be read further away
        return windows.DETECT
    return WIDTH, HEIGHT


def _add_to_frigate(config: dict, name: str) -> None:
    width, height = detect_size()
    go2rtc = config.setdefault("go2rtc", {})
    streams = go2rtc.setdefault("streams", {})
    streams[name] = f"http://host.docker.internal:8710/{name}.ts"
    if config.get("cameras") is None:
        config["cameras"] = {}
    # An empty {} in the file would otherwise make everything added stay on one line.
    if hasattr(config["cameras"], "fa"):
        config["cameras"].fa.set_block_style()
    config["cameras"][name] = {
        "ffmpeg": {
            "inputs": [
                {
                    "path": f"rtsp://127.0.0.1:8554/{name}",
                    "input_args": "preset-rtsp-restream",
                    "roles": ["detect", "record"],
                }
            ]
        },
        "detect": {"width": width, "height": height, "fps": FPS},
        "motion": {
            "mask": {
                "recorded_time": {
                    "friendly_name": "Recorded time",
                    "coordinates": "0.6,0.94,1,0.94,1,1,0.6,1",
                },
                "camera_clock": dict(windows.CLOCK_MASK),
            }
        },
    }
    if files.on_windows():
        # Between clips this is only a gray picture, which is not worth keeping.
        config["cameras"][name]["record"] = {"continuous": {"days": 0}}


def _remove_from_frigate(config: dict, name: str) -> None:
    (config.get("cameras") or {}).pop(name, None)
    streams = (config.get("go2rtc") or {}).get("streams") or {}
    streams.pop(name, None)
