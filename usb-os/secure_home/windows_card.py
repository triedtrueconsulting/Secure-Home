"""Uses an NVIDIA graphics card of the PC to find people and vehicles.

Windows passes its driver into this system by itself. The container only needs that
folder and one device, so nothing has to be installed. See windows/README.md.
"""

import shutil
import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Any

from . import files, windows

DEVICE = Path("/dev/dxg")
# Only there if the driver in Windows is NVIDIA's
DRIVER = Path("/usr/lib/wsl/lib/libcuda.so.1")
TEST = Path(__file__).with_name("windows_card_test.py")
MODELS = "/opt/secure-home/models"
FRIGATE = "/opt/secure-home/frigate-app/frigate"
# A broken driver can also hang. The first start of a new driver takes longest.
TEST_SECONDS = 120
# Frigate for the card is 5 GB to download and about 12 GB unpacked, and for a while the
# one without it is there as well.
NEEDS_FREE = 30e9

# The name is what Frigate's System page shows.
ON_CARD = {"graphics_card": {"type": "onnx"}}
ON_PROCESSOR = {"ov": {"type": "openvino", "device": "CPU"}}


def present() -> bool:
    return DEVICE.exists() and DRIVER.exists()


def has_room() -> bool:
    drive = windows.DRIVE.match(windows.host()["storage"])
    return bool(drive) and shutil.disk_usage(drive[0]).free >= NEEDS_FREE


def works(image: str) -> bool:
    """Whether the card finds the same as the processor, and sooner."""
    # What an earlier try left behind if this system was stopped during it
    remove = ["docker", "rm", "-f", "frigate-card-test"]
    subprocess.run(remove, capture_output=True)
    command = ["docker", "run", "--rm", "--name", "frigate-card-test"]
    command += ["--network", "none", "--device", str(DEVICE)]
    command += [
        "-e",
        "LD_LIBRARY_PATH=/usr/lib/wsl/lib",
        "-e",
        "PYTHONPATH=/opt/frigate",
    ]
    command += ["-v", "/usr/lib/wsl:/usr/lib/wsl:ro", "-v", f"{TEST}:/test.py:ro"]
    command += ["-v", f"{MODELS}:/secure-home-models:ro"]
    command += ["-v", f"{FRIGATE}:/opt/frigate/frigate:ro"]
    command += ["--entrypoint", "python3", image, "/test.py"]
    try:
        done = subprocess.run(
            command, capture_output=True, text=True, timeout=TEST_SECONDS
        )
    except subprocess.TimeoutExpired:
        subprocess.run(remove, capture_output=True)
        print("The graphics card did not answer in time. The processor does its work")
        return False
    said = (done.stdout + done.stderr).strip()
    if done.returncode == 0:
        print(done.stdout.strip().splitlines()[-1])
        return True
    print(
        f"The graphics card can't be used. The processor does its work: {said[-1500:]}"
    )
    return False


def choose(config: Any, card: bool) -> bool:
    """Say in Frigate's settings what finds objects. Returns whether that changed.

    Detectors that the owner chose stay as they are.
    """
    old, new = (ON_PROCESSOR, ON_CARD) if card else (ON_CARD, ON_PROCESSOR)
    changed = config.get("detectors") == old
    if changed:
        config["detectors"] = new
    # These are quick enough on the processor. Frigate for the card would otherwise
    # look for one, also when there is none that works.
    for part in ("lpr", "face_recognition"):
        section = config.get(part)
        if section and "device" not in section:
            section["device"] = "CPU"
            changed = True
    return changed


def use(card: bool) -> None:
    editor, config = windows.load_frigate()
    if choose(config, card):
        text = StringIO()
        editor.dump(config, text)
        files.write_text(files.FRIGATE_CONFIG, text.getvalue())


def main() -> None:
    match sys.argv[1:]:
        case ["present"]:
            sys.exit(not present())
        case ["room"]:
            sys.exit(not has_room())
        case ["works", image]:
            sys.exit(not works(image))
        case ["use", "card" | "processor" as what]:
            use(what == "card")
        case _:
            sys.exit("Use present, room, works IMAGE, or use card|processor")


if __name__ == "__main__":
    main()
