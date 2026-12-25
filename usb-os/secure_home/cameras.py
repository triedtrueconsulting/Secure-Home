"""Add and remove Tapo cameras for the bridge, and for Frigate in full mode."""

import ipaddress
import os
import re
import subprocess
from io import StringIO
from pathlib import Path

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


def add_camera(name: str, host: str, password: str, mode: str) -> None:
    cameras = list_cameras()
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,30}", name):
        raise CameraError(
            "Start the name with a letter, and use only small letters, numbers and _"
        )
    if name in cameras:
        raise CameraError("There is already a camera with that name")
    most = windows.MAX_CAMERAS if files.on_windows() else MAX_CAMERAS
    if len(cameras) >= most:
        raise CameraError(f"Secure-Home runs up to {most} cameras. Remove one first")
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

    if password:
        escaped = re.sub(r'([\\"$`])', r"\\\1", password)
        files.write_text(files.TAPO_PASSWORD, f'TAPO_PASSWORD="{escaped}"\n')
    camera_net.reserve(host)
    _save(cameras | {name: host}, mode)
    if mode == "full":
        _edit_frigate(lambda config: _add_to_frigate(config, name))
    restart_services(mode)


def remove_camera(name: str, mode: str) -> None:
    cameras = list_cameras()
    if cameras.pop(name, None) is None:
        raise CameraError("There is no camera with that name")
    _save(cameras, mode)
    if mode == "full":
        _edit_frigate(lambda config: _remove_from_frigate(config, name))
    restart_services(mode)


def ensure_frigate_config() -> None:
    if not files.FRIGATE_CONFIG.exists():
        files.FRIGATE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        text = windows.FRIGATE_CONFIG if files.on_windows() else BASE_FRIGATE_CONFIG
        files.write_text(files.FRIGATE_CONFIG, text)


def restart_services(mode: str) -> None:
    services = {
        "full": ["secure-home-bridge", "secure-home-frigate"],
        "lite": ["secure-home-clips"],
        "screen": ["secure-home-bridge"],
    }.get(mode, [])
    if services:
        subprocess.run(["systemctl", "--no-block", "restart", *services], check=True)


def _save(cameras: dict[str, str], mode: str) -> None:
    if not cameras:
        files.TAPO_CONFIG.unlink(missing_ok=True)
        return
    config = {
        "cameras": {name: {"host": host} for name, host in cameras.items()},
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
    }
    if mode in CLIPS_GB:
        config["max_gb"] = CLIPS_GB[mode]
    if files.on_windows():
        config |= windows.BRIDGE | {"max_gb": windows.CLIPS_GB}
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
    # A larger picture, so that plates and faces can be read further away
    return windows.DETECT if files.on_windows() else (WIDTH, HEIGHT)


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
                }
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
