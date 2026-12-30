"""Prepare Frigate's settings. Runs before Frigate at every start of the app.

The first time, it writes settings that suit this computer. After that it only adds
cameras that a Tapo bridge offers and Frigate doesn't have yet. It never changes or
removes anything that is already in the settings, except for what plates and faces need
when settings.env asks for them.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from io import StringIO
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML

CONFIG = Path("/config/config.yml")
CPU_INFO = Path("/proc/cpuinfo")
MEMORY_INFO = Path("/proc/meminfo")
GPU_VENDORS = Path("/sys/class/drm")
FFPROBE = "/usr/lib/ffmpeg/8.0/bin/ffprobe"

BRIDGE_PORT = 8710
INTEL = "0x8086"
# Plate reading needs 4 GB on top of what TrueNAS itself uses.
PLATE_MEMORY_GB = 8
# With fewer cores, three cameras playing clips already keep the processor busy.
ENOUGH_CORES = 4
SMALL_WIDTH = 640
READERS = ["lpr", "vehicle_recognition", "face_recognition"]

BASE_CONFIG = """\
# Made by Secure-Home on its first start. Change it here or in Frigate's Settings.
mqtt:
  enabled: false

detectors:
  ov:
    type: openvino
    device: {device}
model:
  width: 300
  height: 300
  input_tensor: nhwc
  input_pixel_format: bgr
  path: /openvino-model/ssdlite_mobilenet_v2.xml
  labelmap_path: /openvino-model/coco_91cl_bkgr.txt

detect:
  enabled: true
  fps: 5
objects:
  track: [person, car, motorcycle]

# Video is saved as the camera sends it, and only when something moves.
record:
  enabled: true
  continuous:
    days: 0
  motion:
    days: 7
  alerts:
    retain:
      days: 30
  detections:
    retain:
      days: 30
# All cameras in one picture. Costs processor time.
birdseye:
  enabled: {plates}
snapshots:
  enabled: true
  retain:
    default: 30
    objects:
      car: 90
      motorcycle: 90

# Reads plates and keeps the vehicle log. Color, make and model need an AI
# provider: see docs/docs/configuration/vehicle_log.md in the repository.
lpr:
  enabled: {plates}
vehicle_recognition:
  enabled: {plates}
  ai_details: false

cameras: {{}}
version: 0.18-0
"""


class SetupError(Exception):
    """Something the user has to fix before Frigate can run."""


def processor_flags() -> set[str]:
    found = re.search(r"^flags\s*:(.*)$", CPU_INFO.read_text(), re.MULTILINE)
    return set(found[1].split()) if found else set()


def core_count() -> int:
    text = CPU_INFO.read_text()
    sockets = re.findall(r"^physical id\s*: (\d+)$", text, re.MULTILINE)
    cores = re.findall(r"^core id\s*: (\d+)$", text, re.MULTILINE)
    # Two threads of one core have the same pair of numbers.
    return len(set(zip(sockets, cores, strict=False))) or os.cpu_count() or 1


def is_small() -> bool:
    return core_count() < ENOUGH_CORES


def memory_gb() -> float:
    found = re.search(r"^MemTotal:\s*(\d+) kB", MEMORY_INFO.read_text(), re.MULTILINE)
    return int(found[1]) / 1024**2 if found else 0


def has_intel_gpu() -> bool:
    vendors = GPU_VENDORS.glob("renderD*/device/vendor")
    return any(vendor.read_text().strip() == INTEL for vendor in vendors)


def first_config() -> str:
    if not {"avx", "avx2"} <= processor_flags():
        raise SetupError(
            "This computer's processor has no AVX2, which Frigate needs. "
            "If TrueNAS runs in a virtual machine, set its processor type to 'host'."
        )
    device = "GPU" if has_intel_gpu() else "CPU"
    # A computer sold as 8 GB reports a little less.
    enough_memory = memory_gb() >= PLATE_MEMORY_GB * 0.9
    plates = enough_memory and not is_small()
    print(
        f"First start: detection on the {device}, "
        f"plate reading {'on' if plates else 'off'}"
    )
    return BASE_CONFIG.format(device=device, plates=str(plates).lower())


def bridges(environment: dict[str, str]) -> list[str]:
    hosts = []
    if netbook := environment.get("NETBOOK", "").strip():
        if not re.fullmatch(r"[A-Za-z0-9.-]+", netbook):
            raise SetupError("NETBOOK in settings.env must look like 192.168.1.30")
        hosts.append(netbook)
    if environment.get("TAPO_PASSWORD"):
        hosts.append("tapo-bridge")
    return [f"http://{host}:{BRIDGE_PORT}" for host in hosts]


def offered_cameras(bridge: str, tries: int = 5, wait: float = 3) -> list[str]:
    for attempt in range(tries):
        if attempt:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(f"{bridge}/status", timeout=5) as answer:
                names = list(json.load(answer))
        except (OSError, ValueError) as error:
            problem = error
            continue
        return [name for name in names if re.fullmatch(r"[A-Za-z0-9_]+", name)]
    print(f"No answer from {bridge}, so no new cameras from there: {problem}")
    return []


def picture_size(url: str) -> tuple[int, int]:
    command = [FFPROBE, "-v", "error", "-select_streams", "v:0"]
    command += ["-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", url]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=45, check=False
        )
        found = re.match(r"(\d+)x(\d+)", result.stdout)
    except (OSError, subprocess.TimeoutExpired):
        found = None
    # The size that the netbook uses
    return (int(found[1]), int(found[2])) if found else (1280, 720)


def add_camera(config: dict[str, Any], name: str, url: str) -> None:
    width, height = picture_size(url)
    if is_small() and width > SMALL_WIDTH:
        # Only for detection. The recording keeps its full size.
        width, height = SMALL_WIDTH, round(height * SMALL_WIDTH / width / 2) * 2
    if not config.get("go2rtc"):
        config["go2rtc"] = {}
    if not config["go2rtc"].get("streams"):
        config["go2rtc"]["streams"] = {}
    config["go2rtc"]["streams"][name] = url
    if not config.get("cameras"):
        config["cameras"] = {}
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
        "detect": {"width": width, "height": height, "fps": 5},
        "motion": {
            "mask": {
                # The bridge prints the time here, which would count as motion.
                "recorded_time": {
                    "friendly_name": "Recorded time",
                    "coordinates": "0.6,0.94,1,0.94,1,1,0.6,1",
                }
            }
        },
    }
    print(f"Added camera {name} from {url}")


def read_plates_and_faces(config: dict[str, Any]) -> None:
    """Turn both on, with a picture large enough to read them in."""
    for name in READERS:
        if not config.get(name):
            config[name] = {}
        config[name]["enabled"] = True
    # The large one takes 20 times as long.
    config["face_recognition"].setdefault("model_size", "small")
    for camera in (config.get("cameras") or {}).values():
        detect = camera.get("detect") or {}
        width, height = detect.get("width"), detect.get("height")
        if width == SMALL_WIDTH and height:
            detect["width"], detect["height"] = width * 2, height * 2


def write(text: str) -> None:
    """Replace the file in one step, so a power cut never leaves half of it."""
    temporary = CONFIG.with_suffix(".tmp")
    with temporary.open("w") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(CONFIG)


def update(environment: dict[str, str], tries: int = 5) -> bool:
    """Bring the settings up to date. Returns whether anything changed."""
    # Frigate also accepts this name, but a new config.yml would hide it.
    if CONFIG.with_suffix(".yaml").exists():
        raise SetupError("Rename config.yaml in the config folder to config.yml")
    sources = bridges(environment)
    first = not CONFIG.exists()
    if first:
        write(first_config())

    editor = YAML()  # keeps the comments
    config = editor.load(CONFIG.read_text()) or {}
    before = json.dumps(config, default=str)
    for bridge in sources:
        for name in offered_cameras(bridge, tries):
            if name not in (config.get("cameras") or {}):
                add_camera(config, name, f"{bridge}/{name}.ts")
    if environment.get("PLATES_AND_FACES", "").strip().lower() in {"on", "yes", "true"}:
        read_plates_and_faces(config)
    if json.dumps(config, default=str) == before:
        return first
    text = StringIO()
    editor.dump(config, text)
    write(text.getvalue())
    return True


def main() -> None:
    update(dict(os.environ))
    print("Secure-Home is ready to start")


if __name__ == "__main__":
    try:
        main()
    except SetupError as error:
        sys.exit(f"Setup stopped: {error}")
