"""What is different when Secure-Home runs inside the Windows app.

There, this system is a guest of Windows. The Windows program passes on what only it
can see, such as the PC's address, in the file below. See windows/README.md.
"""

import json
import os
import re
import shutil
import subprocess
import time
from io import StringIO
from typing import Any

from ruamel.yaml import YAML

from . import camera_net, files, router_wifi, watch

HOST = files.WINDOWS
FRIGATE_ENV = files.ETC / "frigate.env"
PROGRESS = files.RUN / "download.json"
BRIDGE_PYTHON = "/opt/secure-home/venv/bin/python"
# The search takes about 10. A small laptop that just started needs far longer.
FIND_SECONDS = 60
DRIVE = re.compile(r"/mnt/[a-z](?=/)")
VISION_MODEL = "qwen3-vl:4b"

# Cameras and pictures for a computer with processor power to spare
MAX_CAMERAS = 8
# The bridge's video for Frigate is exactly what Frigate searches. A larger or faster one
# took almost twice the processor time and was made smaller again unseen. The clips that
# come from the camera keep their full quality.
DETECT = (1920, 1080)
BRIDGE = {"width": DETECT[0], "height": DETECT[1], "fps": 5, "clips_at_once": 3}
# The bridge's own copies of Tapo clips, on top of the recordings
CLIPS_GB = 40

FRIGATE_CONFIG = """\
# Made by Secure-Home. You can change it here or in Frigate's own settings.
mqtt:
  enabled: false

# YOLOX-S finds small and distant people better than Frigate's standard model.
detectors:
  ov:
    type: openvino
    device: CPU
model:
  model_type: yolox
  width: 640
  height: 640
  input_tensor: nchw
  input_dtype: float_denorm
  input_pixel_format: bgr
  path: /secure-home-models/yolox_s.onnx
  labelmap_path: /labelmap/coco-80.txt

detect:
  enabled: true
  fps: 5
# The animals are only tracked to tell you when it was nobody but them.
objects:
  track: [person, car, motorcycle, cow, horse, sheep, dog]
review:
  detections:
    labels: [person, car, motorcycle]

# How much space this may use is set in the Windows app. When it is full, the oldest
# recordings are deleted first.
record:
  enabled: true
  continuous:
    days: 3
  motion:
    days: 14
  alerts:
    retain:
      days: 90
  detections:
    retain:
      days: 30
snapshots:
  enabled: true
  retain:
    default: 30
    objects:
      person: 90
      car: 90
      motorcycle: 90
birdseye:
  enabled: false

# These three can be turned on and off on the System page.
lpr:
  enabled: true
  # About 40 by 13 pixels. Smaller plates can't be read.
  min_area: 500
# Only names people you add yourself. Everyone else stays unknown.
face_recognition:
  enabled: true
  # Large finds far more people at night. It needs about 0.6 seconds of one processor
  # core for each look at a face, and only works while a person is in view.
  model_size: large
  min_faces: 3
  recognition_threshold: 0.9
vehicle_recognition:
  enabled: true
  ai_details: false

cameras: {}
version: 0.18-0
"""


_recorded = {"gb": 0.0, "again": 0.0}


# A Tapo camera writes the date and time at the top left. It changes every second, and
# counted as motion in up to 4 of 5 pictures. People there are still followed.
CLOCK_MASK = {
    "friendly_name": "Camera clock",
    "coordinates": "0,0,0.4,0,0.4,0.08,0,0.08",
}

# What older versions wrote, exactly. Anything else was chosen by the owner.
OLD_TRACK = ["person", "car", "motorcycle"]


def bring_up_to_date(config: Any) -> bool:
    """Give an installation from before this what is new. Returns whether it changed."""
    clocks = [cover_clock(one) for one in (config.get("cameras") or {}).values()]
    return _add_animals(config) or any(clocks)


def cover_clock(camera: Any) -> bool:
    """Keep the clock that a Tapo camera writes into its picture from being motion."""
    masks = (camera.get("motion") or {}).get("mask")
    # Only next to the one that Secure-Home made. Others were drawn by the owner.
    if not isinstance(masks, dict) or list(masks) != ["recorded_time"]:
        return False
    masks["camera_clock"] = dict(CLOCK_MASK)
    return True


def _add_animals(config: Any) -> bool:
    objects = config.get("objects") or {}
    if list(objects.get("track") or []) != OLD_TRACK or "review" in config:
        return False
    fresh = YAML().load(FRIGATE_CONFIG)
    objects["track"] = fresh["objects"]["track"]
    config["review"] = fresh["review"]
    return True


def host() -> dict[str, Any] | None:
    """What the Windows program last said, or None on any other computer."""
    return files.read_json(HOST, None)


def save_host(told: dict[str, Any]) -> None:
    files.write_json(HOST, told)
    HOST.chmod(0o644)  # the phone service chooses its words by it
    lines = {
        "RECORDINGS": told["storage"],
        "MAX_GB": told["max_gb"],
        "KEEP_FREE_GB": told["keep_free_gb"],
    }
    # Compose reads these. A folder name may contain spaces or a dollar sign.
    text = "".join(f"{key}='{value}'\n" for key, value in lines.items())
    files.write_text(FRIGATE_ENV, text)


def storage() -> dict[str, float]:
    """Space for recordings: the smaller of the chosen limit and what the drive has."""
    told = host()
    if not valid_storage(told["storage"]):
        return {"free_gb": 0, "used_percent": 100, "missing": True}
    # The drive, because the folder itself may still have to be made
    disk = shutil.disk_usage(DRIVE.match(told["storage"])[0])
    used = _recorded_gb()
    left = max(min(told["max_gb"] - used, disk.free / 1e9 - told["keep_free_gb"]), 0)
    # The oldest recordings make room for new ones, so a full space is not a problem.
    return {
        "free_gb": round(left, 1),
        "used_percent": round(100 * used / max(used + left, 1)),
        "missing": False,
    }


def _recorded_gb() -> float:
    # Frigate adds up every recording for this, which is not worth doing often.
    if time.monotonic() >= _recorded["again"]:
        usage = watch.ask_frigate("recordings/storage")
        if usage is not None:
            megabytes = [one.get("usage") or 0 for one in usage.values()]
            _recorded["gb"] = sum(map(float, megabytes)) * 2**20 / 1e9
        _recorded["again"] = time.monotonic() + (60 if usage is None else 300)
    return _recorded["gb"]


def progress() -> int | None:
    """How much of Frigate is downloaded, in percent."""
    return files.read_json(PROGRESS, {}).get("percent")


def search_networks() -> list[str] | None:
    """Where a new camera can be. None leaves it to find_cameras."""
    if files.is_guest() or camera_net.load() is None:
        return None
    return [str(camera_net.NETWORK), *router_wifi.home_networks()]


def find_cameras(networks: list[str] | None = None) -> list[dict[str, Any]]:
    """Tapo cameras on the owner's network, or on these. Asking does not wake them."""
    if networks is None and files.is_guest():
        told = host() if files.on_windows() else files.read_json(files.NAS, {})
        networks = (told or {}).get("networks", [])
    elif networks is None:
        networks = router_wifi.home_networks()
    if not networks:
        raise ValueError(f"This {files.computer()} is not connected to your router")
    try:
        result = subprocess.run(
            [BRIDGE_PYTHON, "-m", "tapo_bridge.find", *networks],
            capture_output=True,
            text=True,
            timeout=FIND_SECONDS,
            check=True,
            user="secure-home",
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("The search did not work. Try again in a minute") from None


def load_frigate() -> tuple[YAML, Any]:
    editor = YAML()  # keeps the comments
    return editor, editor.load(files.FRIGATE_CONFIG.read_text())


def ai() -> dict[str, bool]:
    try:
        _, config = load_frigate()
    except FileNotFoundError:
        raise ValueError("Secure-Home is still starting") from None

    def on(section: str, key: str = "enabled") -> bool:
        return bool((config.get(section) or {}).get(key))

    return {
        "plates": on("lpr"),
        "faces": on("face_recognition"),
        "vehicles": on("vehicle_recognition", "ai_details"),
    }


def set_ai(body: dict[str, Any]) -> None:
    """Turn reading plates, naming faces or describing vehicles on or off."""
    part, enabled = body.get("part"), body.get("enabled")
    if part not in ("plates", "faces", "vehicles") or type(enabled) is not bool:
        raise ValueError("Choose what to turn on or off")
    editor, config = load_frigate()
    if part == "plates":
        config.setdefault("lpr", {})["enabled"] = enabled
    elif part == "faces":
        config.setdefault("face_recognition", {})["enabled"] = enabled
    else:
        vehicles = config.setdefault("vehicle_recognition", {})
        vehicles["ai_details"] = enabled
        if enabled:
            vehicles["enabled"] = True
            config["genai"] = {
                "vehicles": {
                    "provider": "ollama",
                    "base_url": "http://ollama:11434",
                    "model": VISION_MODEL,
                }
            }
        elif (config.get("genai") or {}).get("vehicles"):
            del config["genai"]["vehicles"]
            if not config["genai"]:
                del config["genai"]
    text = StringIO()
    editor.dump(config, text)
    files.write_text(files.FRIGATE_CONFIG, text.getvalue())
    subprocess.run(
        ["systemctl", "--no-block", "restart", "secure-home-frigate"], check=True
    )


def valid_storage(folder: str) -> bool:
    """A folder on a Windows drive that is really there.

    Without the drive, everything would be written into this system's own disk.
    """
    drive = DRIVE.match(folder)
    return bool(drive) and "'" not in folder and os.path.ismount(drive[0])
